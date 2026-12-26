import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";

const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: 'http://api.test' });",
  "@/shared/lib/api":
    "export const announceWalletChange = () => { globalThis.streamTestWallet += 1; };" +
    "export const apiUrl = (path) => path;" +
    "export const getApiAuthAccount = () => globalThis.streamTestAccount ?? '';" +
    "export const fetchWithAuthRetry = async (url, init) => globalThis.streamTestFetch ? globalThis.streamTestFetch(url, init) : new Response(globalThis.streamTestBody);",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    if (specifier === "@/shared/lib/sse") {
      return { shortCircuit: true, url: new URL("../../../shared/lib/sse.ts", import.meta.url).href };
    }
    if (specifier === "./stream-events" || specifier === "./pending-tool-calls") {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, import.meta.url).href };
    }
    return nextResolve(specifier, context);
  },
});

const { MAX_RECONNECTS, reconnectDelayMs, streamGeneralistAgent } = await import("./stream.ts");

type Fetch = (url: string, init: RequestInit) => Promise<Response>;
const testGlobals = globalThis as { streamTestFetch?: Fetch; streamTestWallet?: number };

/** Run `body` with fetch stubbed and timers mocked, ticking time until it settles. */
async function withFetch(fetch: Fetch, body: () => Promise<void>): Promise<void> {
  testGlobals.streamTestFetch = fetch;
  testGlobals.streamTestWallet = 0;
  mock.timers.enable({ apis: ["setTimeout"] });
  let settled = false;
  const run = body().finally(() => {
    settled = true;
  });
  try {
    while (!settled) {
      await new Promise((resolve) => setImmediate(resolve));
      mock.timers.tick(500);
    }
    await run;
  } finally {
    mock.timers.reset();
    testGlobals.streamTestFetch = undefined;
  }
}

/** An SSE response that sends one `done` event. */
function doneResponse(): Response {
  return new Response('event: done\ndata: {"assistant_message": "hi"}\n\n');
}

test("the balance refreshes at turn_billed, after done and before the title tail closes the stream", async () => {
  let push: (text: string) => void = () => {};
  let close: () => void = () => {};
  const g = globalThis as { streamTestWallet?: number; streamTestBody?: ReadableStream };
  g.streamTestWallet = 0;
  g.streamTestBody = new ReadableStream({
    start(controller) {
      push = (text) => controller.enqueue(new TextEncoder().encode(text));
      close = () => controller.close();
    },
  });
  const seen: string[] = [];
  const finished = streamGeneralistAgent({} as never, {
    onDone: () => seen.push(`done:${g.streamTestWallet}`),
    onConversationTitle: () => seen.push(`title:${g.streamTestWallet}`),
    onError: () => {},
  } as never);
  const settle = async (count: number) => {
    while (seen.length < count) await new Promise((resolve) => setTimeout(resolve, 1));
  };

  push('event: done\ndata: {"assistant_message": "hi"}\n\n');
  await settle(1);
  // The debit runs after ``done`` on the server, so ``done`` alone must not refresh.
  assert.equal(g.streamTestWallet, 0);
  push("event: turn_billed\ndata: {}\n\n");
  push('event: conversation_title\ndata: {"conversation_id": "c1", "title": "T", "cut_title": "c"}\n\n');
  await settle(2);
  assert.deepEqual(seen, ["done:0", "title:1"]);

  close();
  await finished;
  assert.equal(g.streamTestWallet, 2);
});

test("the reconnect wait doubles from half a second", () => {
  assert.deepEqual([1, 2, 3, 4, 5].map(reconnectDelayMs), [500, 1000, 2000, 4000, 8000]);
});

/** Run `body` while the browser reports `onLine`. */
async function withOnline(onLine: boolean, body: () => Promise<void>): Promise<void> {
  const before = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { value: { onLine }, configurable: true });
  try {
    await body();
  } finally {
    if (before) Object.defineProperty(globalThis, "navigator", before);
    else delete (globalThis as { navigator?: unknown }).navigator;
  }
}

test("a failed connection while offline reconnects with attempt n of max, then clears the notice", async () => {
  let calls = 0;
  const progress: unknown[] = [];
  let done = false;
  await withOnline(false, () =>
    withFetch(
      async () => {
        calls += 1;
        if (calls <= 2) throw new TypeError("Failed to fetch");
        return doneResponse();
      },
      () =>
        streamGeneralistAgent(
          {} as never,
          {
            onReconnect: (p) => progress.push(p),
            onDone: () => {
              done = true;
            },
            onError: () => assert.fail("no error expected"),
          } as never,
        ),
    ),
  );
  assert.equal(calls, 3);
  assert.deepEqual(progress, [
    { attempt: 1, maxAttempts: MAX_RECONNECTS },
    { attempt: 2, maxAttempts: MAX_RECONNECTS },
    null,
  ]);
  assert.equal(done, true);
});

test("a gateway 503 reconnects, and the last failure shows the error", async () => {
  let calls = 0;
  const progress: unknown[] = [];
  const errors: string[] = [];
  await withFetch(
    async () => {
      calls += 1;
      return new Response("Service Unavailable", { status: 503 });
    },
    () =>
      streamGeneralistAgent(
        {} as never,
        {
          onReconnect: (p) => progress.push(p),
          onDone: () => assert.fail("no done expected"),
          onError: (message: string) => errors.push(message),
        } as never,
      ),
  );
  assert.equal(calls, MAX_RECONNECTS + 1);
  assert.equal(progress.length, MAX_RECONNECTS + 1);
  assert.equal(progress.at(-1), null);
  assert.equal(errors.length, 1);
});

test("a 502, a 504 or a backend error does not resend the turn", async () => {
  for (const status of [500, 502, 504]) {
    let calls = 0;
    const progress: unknown[] = [];
    await withFetch(
      async () => {
        calls += 1;
        return new Response("{}", { status });
      },
      () =>
        streamGeneralistAgent(
          {} as never,
          {
            onReconnect: (p) => progress.push(p),
            onDone: () => {},
            onError: () => {},
          } as never,
        ),
    );
    assert.equal(calls, 1);
    assert.deepEqual(progress, []);
  }
});

test("a failed connection while online does not resend the turn", async () => {
  let calls = 0;
  const progress: unknown[] = [];
  const errors: string[] = [];
  await withOnline(true, () =>
    withFetch(
      async () => {
        calls += 1;
        throw new TypeError("Failed to fetch");
      },
      () =>
        streamGeneralistAgent(
          {} as never,
          {
            onReconnect: (p) => progress.push(p),
            onDone: () => assert.fail("no done expected"),
            onError: (message: string) => errors.push(message),
          } as never,
        ),
    ),
  );
  assert.equal(calls, 1);
  assert.deepEqual(progress, []);
  assert.equal(errors.length, 1);
});

test("a stop during the reconnect wait ends quietly and clears the notice", async () => {
  const controller = new AbortController();
  const progress: unknown[] = [];
  const errors: string[] = [];
  await withOnline(false, () =>
    withFetch(
      async () => {
        controller.abort();
        throw new TypeError("Failed to fetch");
      },
      () =>
        streamGeneralistAgent(
          {} as never,
          {
            signal: controller.signal,
            onReconnect: (p) => progress.push(p),
            onDone: () => {},
            onError: (message: string) => errors.push(message),
          } as never,
        ),
    ),
  );
  assert.deepEqual(progress, [{ attempt: 1, maxAttempts: MAX_RECONNECTS }, null]);
  assert.deepEqual(errors, []);
});

test("a Skynet 503 such as hosted_link.unreachable does not resend the turn", async () => {
  let calls = 0;
  const progress: unknown[] = [];
  const errors: Array<[string, string | undefined]> = [];
  await withFetch(
    async () => {
      calls += 1;
      return new Response(
        JSON.stringify({ detail: "Hosted is unreachable", code: "hosted_link.unreachable" }),
        {
          status: 503,
        },
      );
    },
    () =>
      streamGeneralistAgent(
        {} as never,
        {
          onReconnect: (p) => progress.push(p),
          onDone: () => assert.fail("no done expected"),
          onError: (message: string, code?: string) => errors.push([message, code]),
        } as never,
      ),
  );
  assert.equal(calls, 1);
  assert.deepEqual(progress, []);
  assert.deepEqual(errors, [["Hosted is unreachable", "hosted_link.unreachable"]]);
});

test("an edge 503, then a good answer, streams the turn with no error", async () => {
  let calls = 0;
  let done = false;
  await withFetch(
    async () => {
      calls += 1;
      return calls === 1
        ? new Response("<html>Service Unavailable</html>", { status: 503 })
        : doneResponse();
    },
    () =>
      streamGeneralistAgent(
        {} as never,
        {
          onDone: () => {
            done = true;
          },
          onError: () => assert.fail("no error expected"),
        } as never,
      ),
  );
  assert.equal(calls, 2);
  assert.equal(done, true);
});

test("a connection that drops after the send while it was online does not resend the turn", async () => {
  const nav = { onLine: true };
  const before = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true });
  let calls = 0;
  const errors: string[] = [];
  try {
    await withFetch(
      async () => {
        calls += 1;
        nav.onLine = false;
        throw new TypeError("Failed to fetch");
      },
      () =>
        streamGeneralistAgent(
          {} as never,
          {
            onReconnect: () => assert.fail("no reconnect expected"),
            onDone: () => assert.fail("no done expected"),
            onError: (message: string) => errors.push(message),
          } as never,
        ),
    );
  } finally {
    if (before) Object.defineProperty(globalThis, "navigator", before);
    else delete (globalThis as { navigator?: unknown }).navigator;
  }
  assert.equal(calls, 1);
  assert.equal(errors.length, 1);
});

test("a turn whose CLI account is not known sends nothing and asks for a choice", async () => {
  let calls = 0;
  const errors: string[] = [];
  await withFetch(
    async () => {
      calls += 1;
      return doneResponse();
    },
    () =>
      streamGeneralistAgent(
        { cli_account: "" } as never,
        { onDone: () => {}, onError: (message: string) => errors.push(message) } as never,
      ),
  );
  assert.equal(calls, 0);
  assert.deepEqual(errors, ["cli_accounts.unknown"]);
});

test("a stream that breaks off is a lost connection, and an error event is not", async () => {
  const codes: unknown[] = [];
  const handlers = { onError: (_message: string, code?: string) => codes.push(code) } as never;
  const broken = new ReadableStream({ start: (controller) => controller.error(new Error("socket closed")) });
  const failed = 'event: error\ndata: {"error": "limit reached"}\n\n';
  for (const body of [broken, failed]) {
    await withFetch(async () => new Response(body), () => streamGeneralistAgent({} as never, handlers));
  }
  assert.equal(codes[0], "connection_lost");
  assert.equal(codes.length, 2);
  assert.notEqual(codes[1], "connection_lost");
});

const DONE = 'event: done\ndata: {"assistant_message": "hi"}\n\n';
const FAILED = 'event: error\ndata: {"error": "limit", "code": "limit"}\n\n';
const PART = 'event: message_patch\ndata: {"chunk": "partial"}\n\n';

/** A response that sends `text`, and then closes, breaks off, or stays open until `signal` aborts. */
function endingResponse(text: string, end: "close" | "drop" | "stop", signal?: AbortSignal | null): Response {
  let sent = false;
  return new Response(
    new ReadableStream({
      pull(controller) {
        if (!sent && text) {
          sent = true;
          return controller.enqueue(new TextEncoder().encode(text));
        }
        if (end === "close") return controller.close();
        if (end === "drop") return controller.error(new Error("socket closed"));
        signal!.addEventListener("abort", () => controller.error(new DOMException("stopped", "AbortError")));
      },
    }),
  );
}

for (const [name, text, end, ends] of [
  ["a close without done or error", PART, "close", ["connection_lost"]],
  ["a close before any event", "", "close", ["connection_lost"]],
  ["done", PART + DONE, "close", ["done"]],
  ["an error event", PART + FAILED, "close", ["limit"]],
  ["Stop", PART, "stop", []],
  ["a network drop", PART, "drop", ["connection_lost"]],
  ["a network drop after done", DONE, "drop", ["done"]],
  ["a network drop after an error event", FAILED, "drop", ["limit"]],
  ["an error event after done", DONE + FAILED, "close", ["done"]],
  ["Stop after done", DONE, "stop", ["done"]],
] as const) {
  test(`a turn that ends with ${name} calls its end handler ${ends.length ? "once" : "never"}`, async () => {
    const seen: unknown[] = [];
    const page = new AbortController();
    const handlers = {
      signal: page.signal,
      onMessagePatch: () => {},
      onDone: () => seen.push("done"),
      onError: (_message: string, code?: string) => seen.push(code),
    } as never;
    await withFetch(
      async (_url, init) => {
        if (end === "stop") setImmediate(() => setImmediate(() => page.abort()));
        return endingResponse(text, end, init.signal);
      },
      () => streamGeneralistAgent({} as never, handlers),
    );
    assert.deepEqual(seen, ends);
  });
}

test("a stream that the server closes normally after the user's Stop is no error", async () => {
  const seen: unknown[] = [];
  const page = new AbortController();
  const handlers = { signal: page.signal, onError: () => seen.push("error") } as never;
  await withFetch(
    async () => {
      page.abort();
      return endingResponse("", "close");
    },
    () => streamGeneralistAgent({} as never, handlers),
  );
  assert.deepEqual(seen, []);
});

test("a validation error shows a message, never its JSON", async () => {
  for (const status of [422, 503]) {
    const errors: string[] = [];
    let calls = 0;
    await withFetch(
      async () => {
        calls += 1;
        return new Response(JSON.stringify({ detail: [{ loc: ["body", "media_ids"], msg: "too long" }] }), { status });
      },
      () => streamGeneralistAgent({} as never, { onError: (message: string) => errors.push(message) } as never),
    );
    assert.equal(calls, 1);
    assert.equal(errors.length, 1);
    assert.doesNotMatch(errors[0]!, /[{[]|media_ids/);
  }
});

test("an account change during the reconnect wait does not send the turn as the new account", async () => {
  const g = globalThis as { streamTestAccount?: string };
  const online = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  try {
    for (const cause of ["edge 503", "offline"]) {
      Object.defineProperty(globalThis, "navigator", {
        configurable: true,
        value: { onLine: cause !== "offline" },
      });
      g.streamTestAccount = "a";
      const senders: (string | undefined)[] = [];
      const progress: unknown[] = [];
      const errors: string[] = [];
      await withFetch(
        async () => {
          senders.push(g.streamTestAccount);
          if (senders.length > 1) return doneResponse();
          if (cause === "offline") throw new TypeError("Failed to fetch");
          return new Response("Service Unavailable", { status: 503 });
        },
        () =>
          streamGeneralistAgent({} as never, {
            onReconnect: (p: unknown) => {
              progress.push(p);
              g.streamTestAccount = "b";
            },
            onDone: () => {},
            onError: (message: string) => errors.push(message),
          } as never),
      );
      assert.deepEqual(senders, ["a"], cause);
      assert.equal(progress.at(-1), null, cause);
      assert.equal(errors.length, 1, cause);
    }
  } finally {
    delete g.streamTestAccount;
    if (online) Object.defineProperty(globalThis, "navigator", online);
    else delete (globalThis as { navigator?: unknown }).navigator;
  }
});
