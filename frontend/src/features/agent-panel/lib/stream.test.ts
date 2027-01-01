import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";

const stubs: Record<string, string> = {
  // No turn is on the local chat engine here; `engine-turns.test.ts` has those.
  "./engine-turns": ["answerEngineApproval", "answerEngineQuestion", "engineChatOf", "isEngineTurn", "joinEngineTurn", "onEngine", "runEngineTurn", "stopEngineSubagent", "stopEngineTurn"].map((name) => `export const ${name} = () => null;`).join(""),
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

const { MAX_RECONNECTS, MAX_REJOINS, reconnectDelayMs, rejoinDelayMs, stopTurn, streamGeneralistAgent } = await import("./stream.ts");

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

// --- Detached turns (SKY-1714) ---

const LOG = "a".repeat(16);
const TURN = "41";
const SEND = { user_message: "hi", detach: true, client_turn_id: "send-0123456789" };

/** The events of a turn as the server writes them, each with its id. */
function turnEvents(log = LOG): string[] {
  const events: [string, object][] = [
    ["conversation_meta", { conversation_id: "c1", title: "T", turn_id: TURN }],
    ...["שלום ", "to ", "the ", "world"].map((chunk): [string, object] => ["message_patch", { chunk }]),
    ["done", { assistant_message: "שלום to the world" }],
    ["conversation_title", { conversation_id: "c1", title: "Named", cut_title: "T" }],
    ["turn_end", {}],
  ];
  return events.map(([event, data], i) => `id: ${log}:${i + 1}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

/** A response with `text`, whose connection then breaks or closes. */
function cut(text: Uint8Array | string, how: "break" | "close" = "break"): Response {
  const bytes = typeof text === "string" ? new TextEncoder().encode(text) : text;
  let sent = false;
  return new Response(
    new ReadableStream({
      pull(controller) {
        if (!sent && bytes.length) {
          sent = true;
          controller.enqueue(bytes);
        } else if (how === "close") controller.close();
        else controller.error(new TypeError("network error"));
      },
    }),
  );
}

/** The server's side of the follow route: every event after the id in the URL. */
function rest(url: string, events: string[]): Response {
  const last = Number(/last_event_id=[0-9a-f]+:(\d+)$/.exec(url)?.[1] ?? 0);
  return new Response(events.slice(last).join(""));
}

/** Handlers that note all that a turn shows, as one list. */
function recorder(signal?: AbortSignal) {
  const seen: string[] = [];
  const note = (name: string) => (...args: unknown[]) => void seen.push(`${name} ${JSON.stringify(args)}`);
  const handlers = {
    onConversationMeta: note("meta"),
    onMessagePatch: (chunk: string) => void seen.push(`text ${chunk}`),
    onDone: note("done"),
    onConversationTitle: note("title"),
    onError: note("error"),
    onFollow: note("follow"),
    onReplay: note("replay"),
    onGone: async (gone: unknown) => {
      seen.push(`gone ${JSON.stringify(gone)}`);
      return null;
    },
    ...(signal ? { signal } : {}),
  };
  return { seen, handlers: handlers as never };
}

async function follow(fetch: Fetch, req: object = SEND, signal?: AbortSignal): Promise<string[]> {
  const { seen, handlers } = recorder(signal);
  await withFetch(fetch, () => streamGeneralistAgent(req as never, handlers));
  return seen;
}

test("a drop at any byte gives the same turn as no drop", async () => {
  const events = turnEvents();
  const whole = await follow(async () => new Response(events.join("")));
  assert.equal(whole.filter((line) => line.startsWith("text")).join(""), "text שלום text to text the text world");
  assert.equal(whole.length, 7);
  const bytes = new TextEncoder().encode(events.join(""));
  for (const how of ["break", "close"] as const) {
    // From the first byte after the first event on, the client knows the turn.
    for (let at = new TextEncoder().encode(events[0]).length; at < bytes.length; at += 7) {
      const calls: string[] = [];
      const seen = await follow(async (url, init) => {
        calls.push(`${init.method} ${url}`);
        return calls.length === 1 ? cut(bytes.slice(0, at), how) : rest(url, events);
      });
      assert.deepEqual(seen, whole, `${how} at ${at}`);
      // Only the blank line after the last event is missing then, so the turn is whole.
      if (how === "close" && at >= bytes.length - 2) continue;
      assert.match(calls[1]!, new RegExp(`^GET .*/turns/${TURN}/events\\?last_event_id=${LOG}:\\d$`));
      assert.equal(calls.length, 2);
    }
  }
});

test("repeated and older events change nothing", async () => {
  const events = turnEvents();
  const whole = await follow(async () => new Response(events.join("")));
  const twice = await follow(async () => new Response(events.flatMap((e, i) => [e, e, ...events.slice(0, i)]).join("")));
  assert.deepEqual(twice, whole);
});

test("a request whose answer is lost goes again unchanged, with growing delays", async () => {
  const bodies: string[] = [];
  const answers = [
    async () => new Response("Bad gateway", { status: 502 }),
    () => Promise.reject(new TypeError("Failed to fetch")),
    async () => new Response("", { status: 504 }),
    async () => cut(""),
    async () => new Response(turnEvents().join("")),
  ];
  const progress: unknown[] = [];
  const { seen, handlers } = recorder();
  Object.assign(handlers as object, { onReconnect: (p: unknown) => progress.push(p) });
  await withFetch(
    async (_url, init) => {
      assert.equal(init.method, "POST");
      bodies.push(String(init.body));
      return answers[bodies.length - 1]!();
    },
    () => streamGeneralistAgent(SEND as never, handlers),
  );
  assert.deepEqual([...new Set(bodies)], [JSON.stringify(SEND)]);
  assert.equal(seen.filter((line) => line.startsWith("done")).length, 1);
  const of = (attempt: number) => ({ attempt, maxAttempts: MAX_REJOINS });
  assert.deepEqual(progress, [of(1), of(2), of(3), null, of(4), null]);
  assert.deepEqual([1, 2, 5, 6, 7, 20].map(rejoinDelayMs), [500, 1000, 8000, 16000, 30000, 30000]);
});

test("a first request that fails goes again by itself only while the browser is offline", async () => {
  for (const online of [true, false]) {
    let calls = 0;
    let seen: string[] = [];
    await withOnline(online, async () => {
      seen = await follow(async () => {
        calls += 1;
        if (calls === 1) throw new TypeError("Failed to fetch");
        return new Response(turnEvents().join(""));
      });
    });
    assert.equal(calls, online ? 1 : 2);
    if (online) assert.deepEqual(seen, ['error ["auto.features.agent.panel.lib.stream.literal.1","connection_lost"]']);
    else assert.match(seen.at(-1)!, /^title/);
  }
});

test("a repeated request whose first turn cannot be followed loads the saved chat", async () => {
  const first = { conversation_id: "c9", turn_id: TURN, state: "finished" };
  assert.deepEqual(await follow(async () => Response.json(first)), ['gone {"hadEvents":false,"conversationId":"c9"}']);
});

test("a refusal by the server ends the request with its text", async () => {
  for (const [status, body] of [[402, { detail: "No credit", code: "funds" }], [500, {}], [503, { detail: "Not saved" }]] as const) {
    let calls = 0;
    const seen = await follow(async () => (calls++, Response.json(body, { status })));
    assert.equal(calls, 1);
    assert.equal(seen.length, 1);
    assert.match(seen[0]!, "detail" in body ? new RegExp(`^error \\["${body.detail}`) : /^error /);
  }
});

test("410, 403 and 404 load the saved chat once, and a 401 shows the lost connection", async () => {
  for (const [status, end] of [[410, "gone"], [404, "gone"], [403, "gone"], [401, "error"]] as const) {
    let calls = 0;
    const seen = await follow(async () => {
      calls += 1;
      return calls === 1 ? cut(turnEvents().slice(0, 2).join("")) : Response.json({ detail: "no" }, { status });
    });
    assert.equal(calls, 2);
    assert.equal(seen.at(-1), end === "gone" ? 'gone {"hadEvents":true}' : 'error ["auto.features.agent.panel.lib.stream.literal.3","connection_lost"]');
  }
});

for (const [reader, meta] of [["editor", '{"conversation_id":"c1"}'], ["owner", null]] as const) {
  test(`a turn that the ${reader} cannot follow again loads the saved chat and is not sent again`, async () => {
    const events = turnEvents();
    // The server names the turn only to the owner, who gets a 404 when the message was edited or deleted.
    if (meta) events[0] = events[0]!.replace(/data: .*/, `data: ${meta}`);
    const calls: string[] = [];
    const seen = await follow(
      async (_url, init) => {
        calls.push(String(init.method));
        return init.method === "GET" ? new Response("", { status: 404 }) : cut(events.slice(0, 3).join(""));
      },
      { ...SEND, conversation_id: "c1" },
    );
    assert.equal(seen.at(-1), 'gone {"hadEvents":true}');
    assert.deepEqual(calls, reader === "owner" ? ["POST", "GET"] : ["POST"]);
  });
}

test("a new log loads the saved chat, and none of its events is added to the old ones", async () => {
  const seen = await follow(async (url) =>
    url.includes("/turns/") ? new Response(turnEvents("b".repeat(16)).join("")) : cut(turnEvents().slice(0, 2).join("")),
  );
  assert.deepEqual(seen.slice(1), ["text שלום ", 'gone {"hadEvents":true}']);
});

test("the turn shows an error when the server stays away, and a new event starts the count again", async () => {
  let calls = 0;
  const seen = await follow(async (url) => {
    calls += 1;
    if (calls === 1) return cut(turnEvents()[0]!);
    if (calls === 10) return cut(turnEvents()[1]!);
    if (calls % 2) throw new TypeError("Failed to fetch");
    return new Response("", { status: url ? 502 : 500 });
  });
  // The first try after an event comes at once, and the others wait.
  assert.equal(calls, 11 + MAX_REJOINS);
  assert.match(seen.at(-1)!, /connection_lost/);
  assert.equal(seen.filter((line) => line.startsWith("error")).length, 1);
});

test("a turn that ends without a reply, as after a stop in another tab, loads the saved chat", async () => {
  const [meta, text] = turnEvents();
  const end = `id: ${LOG}:3\nevent: turn_end\ndata: {}\n\n`;
  let calls = 0;
  const seen = await follow(async () => {
    calls += 1;
    return new Response(meta! + text! + end);
  });
  assert.equal(calls, 1);
  assert.deepEqual(seen.slice(1), ["text שלום ", 'gone {"hadEvents":true}']);
  // A turn with its reply needs no read of the chat.
  const whole = await follow(async () => new Response(turnEvents().join("")));
  assert.ok(!whole.some((line) => line.startsWith("gone")));
});

test("a lost tail after the reply ends without an error", async () => {
  const seen = await follow(async (url) => {
    if (url.includes("/turns/")) return new Response("", { status: 410 });
    return cut(turnEvents().slice(0, 6).join(""));
  });
  assert.match(seen.at(-1)!, /^done/);
});

test("a stop during the wait sends and shows nothing more", async () => {
  const controller = new AbortController();
  let calls = 0;
  const { seen, handlers } = recorder(controller.signal);
  Object.assign(handlers as object, { onReconnect: (p: unknown) => p && controller.abort() });
  await withFetch(
    async () => (calls++, cut(calls === 1 ? turnEvents().slice(0, 2).join("") : "")),
    () => streamGeneralistAgent(SEND as never, handlers),
  );
  assert.equal(calls, 2);
  assert.equal(seen.length, 2);
});

test("another account never takes over a turn", async () => {
  const g = globalThis as { streamTestAccount?: string };
  let calls = 0;
  try {
    const seen = await follow(async () => {
      calls += 1;
      g.streamTestAccount = "other";
      throw new TypeError("Failed to fetch");
    });
    assert.equal(calls, 1);
    assert.match(seen.at(-1)!, /^error/);
  } finally {
    delete g.streamTestAccount;
  }
});

test("a connection that is silent for too long is given up, and a comment keeps it", async () => {
  const events = turnEvents();
  let calls = 0;
  let waited = 0;
  const seen = await follow(async (url, init) => {
    calls += 1;
    if (calls > 1) return rest(url, events);
    return new Response(
      new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(events.slice(0, 2).join("")));
          init.signal!.addEventListener("abort", () => controller.error(new DOMException("", "AbortError")));
          const beat = () => {
            waited += 1;
            if (waited > 6) return;
            controller.enqueue(new TextEncoder().encode(": keep-alive\n\n"));
            setTimeout(beat, 15_000);
          };
          setTimeout(beat, 15_000);
        },
      }),
    );
  });
  assert.deepEqual([calls, waited], [2, 7]);
  assert.match(seen.at(-1)!, /^title/);
});

test("a server that does not know detached turns gets the message only once", async () => {
  const plain = turnEvents().slice(0, 3).map((e) => e.replace(/^id: .*\n/, "").replace(`,"turn_id":"${TURN}"`, ""));
  for (const how of ["break", "close"] as const) {
    let calls = 0;
    const seen = await follow(async () => (calls++, cut(plain.join(""), how)));
    assert.equal(calls, 1);
    assert.match(seen.at(-1)!, /connection_lost/);
  }
});

test("a joined turn comes from its first event, and its old events are named", async () => {
  const events = turnEvents();
  const calls: string[] = [];
  const seen = await follow(async (url, init) => {
    calls.push(`${init.method} ${url}`);
    if (calls.length === 1) throw new TypeError("Failed to fetch");
    if (calls.length === 2) return cut(`event: turn_replay\ndata: {"last": 3}\n\n${events.slice(0, 4).join("")}`);
    return rest(url, events);
  }, { turnId: TURN });
  assert.match(calls[1]!, new RegExp(`^GET .*/turns/${TURN}/events$`));
  assert.deepEqual(
    seen.map((line) => line.split(" ")[0]),
    ["follow", "replay", "meta", "text", "text", "replay", "text", "text", "done", "title"],
  );
  assert.deepEqual(seen.filter((line) => line.startsWith("replay")), ["replay [true]", "replay [false]"]);
});

test("the stop of a detached turn goes again until the server has it", async () => {
  let calls = 0;
  const answers = [() => Promise.reject(new TypeError("offline")), async () => new Response("", { status: 502 }), async () => new Response(null, { status: 204 })];
  const bodies = new Set<unknown>();
  await withFetch(async (_url, init) => (bodies.add(init.body), answers[calls++]!()), () => stopTurn("k", "local", true));
  assert.deepEqual([calls, [...bodies]], [3, ['{"steer_key":"k"}']]);
  calls = 0;
  await withFetch(async () => (calls++, new Response("", { status: 502 })), () => stopTurn("k"));
  assert.equal(calls, 1);
});
