import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { afterEach, test } from "node:test";
import type { ChatSummary } from "../types";
import type { EngineError, EngineSessionEvent } from "./client";

const stub = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "@/shared/lib/api": stub("export const apiUrl = (path) => path; export const fetchWithAuthRetry = (...args) => globalThis.fetch(...args);"),
  "@/shared/lib/messages": stub("export const msg = (key) => key;"),
  "@/shared/lib/runtime-env": stub("export const isLocalMode = () => globalThis.localMode;"),
  "@/shared/lib/cli-providers": new URL("../../../shared/lib/cli-providers.ts", import.meta.url).href,
  "@/shared/lib/providers-changed": new URL("../../../shared/lib/providers-changed.ts", import.meta.url).href,
  "./client": new URL("./client.ts", import.meta.url).href,
};
registerHooks({
  resolve: (specifier, context, nextResolve) =>
    stubs[specifier] ? { shortCircuit: true, url: stubs[specifier] } : nextResolve(specifier, context),
});
Object.assign(globalThis, { window: new EventTarget() });
const engineRunsAgain = () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed"));

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { engineCall, engineWatch, keepEngineWatch, openEngineSession, startEngineTurn } = await import("./client.ts");
// @ts-expect-error TS5097: see above.
const { isEngineChat, usesEngine, watchEngineChats } = await import("./active.ts");

interface Call {
  path: string;
  body: unknown;
  signal: AbortSignal | undefined;
}
const realFetch = globalThis.fetch;
let calls: Call[] = [];

/** Each answer serves one call, in order. */
function serve(...answers: Array<(call: Call) => Response | Promise<Response>>): void {
  calls = [];
  globalThis.fetch = (async (path: string, init: RequestInit) => {
    const call = { path, body: JSON.parse(init.body as string) as unknown, signal: init.signal ?? undefined };
    calls.push(call);
    return answers[Math.min(calls.length, answers.length) - 1]!(call);
  }) as typeof fetch;
}

/** A stream that the test writes to. It breaks when the caller stops, as in a browser. */
function live() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (value) => void (controller = value) });
  return {
    send: (text: string) => controller.enqueue(new TextEncoder().encode(text)),
    end: () => controller.close(),
    answer: ({ signal }: Call) => {
      signal?.addEventListener("abort", () => controller.error(signal.reason));
      return new Response(body);
    },
  };
}

/** The backend's shared connection for watches. `limit` is the number of requests that may be open at the same time, as in a browser. */
function watchBackend({ refuse, limit = Infinity }: { refuse?: () => Response | undefined; limit?: number } = {}) {
  const pages: Array<ReturnType<typeof live> & { signal: AbortSignal }> = [];
  const opened: Array<{ page: string; id: string; group: string; method: string; args: unknown[] }> = [];
  const closed: string[] = [];
  let open = 0;
  serve(async (call) => {
    while (open >= limit) {
      call.signal?.throwIfAborted();
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    const [, page, action] = /\/watches(?:\/([^/]+)\/(open|close))?$/.exec(call.path) ?? [];
    if (call.path === "/local/engine/watches") {
      open += 1;
      call.signal!.addEventListener("abort", () => void (open -= 1));
      const stream = live();
      const response = stream.answer(call);
      pages.push({ ...stream, signal: call.signal! });
      stream.send(`{"type":"session","id":"p${pages.length}"}\n`);
      return response;
    }
    const body = call.body as { id: string; group: string; method: string; args: unknown[] };
    if (action === "open") {
      const refusal = refuse?.();
      if (refusal) return refusal;
      opened.push({ ...body, page: page! });
    } else if (action === "close") closed.push(body.id);
    return Response.json({ result: null });
  });
  return {
    pages,
    opened,
    closed,
    line: (index: number, line: unknown) => {
      const watch = opened[index]!;
      pages[Number(watch.page.slice(1)) - 1]!.send(`${JSON.stringify({ type: "watch", id: watch.id, line })}\n`);
    },
  };
}

const refused = (status: number, body: unknown) => () => Response.json(body, { status });

async function until(check: () => boolean): Promise<void> {
  const end = Date.now() + 5_000;
  while (!check()) {
    assert.ok(Date.now() < end, "the wait took too long");
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

afterEach(() => {
  globalThis.fetch = realFetch;
});

test("a call sends its arguments and gives the result", async () => {
  serve(() => Response.json({ result: { ok: 1 } }));
  assert.deepEqual(await engineCall("threads", "rename", "c1", "New"), { ok: 1 });
  assert.equal(calls[0]!.path, "/local/engine/v1/threads/rename");
  assert.deepEqual(calls[0]!.body, { args: ["c1", "New"] });
});

test("a refusal keeps the engine's code, text and reason", async () => {
  serve(refused(409, { code: "refused", message: "No turn.", reason: "idle" }));
  await assert.rejects(engineCall("turns", "stop", "c1"), { name: "EngineError", code: "refused", message: "No turn.", reason: "idle" });
  serve(refused(403, { code: "local.folder_not_picked", detail: "Pick it." }));
  await assert.rejects(startEngineTurn({} as Parameters<typeof startEngineTurn>[0]), { code: "local.folder_not_picked", message: "Pick it." });
  serve(() => {
    throw new TypeError("fetch failed");
  });
  await assert.rejects(engineCall("threads", "list"), { code: "disconnected" });
});

test("a watch joins split lines, skips heartbeats and opens again after a lost connection", async () => {
  const backend = watchBackend();
  const got: unknown[] = [];
  const errors: string[] = [];
  const stop = engineWatch("threads", "watch", [], (value) => got.push(value), (error) => errors.push(error.code));
  await until(() => backend.opened.length === 1);
  const { id } = backend.opened[0]!;
  backend.pages[0]!.send(`{"type":"heartbeat"}\n{"type":"watch","id":"${id}","line":{"type":"value","va`);
  backend.pages[0]!.send('lue":["\u05d0"]}}\n');
  await until(() => got.length === 1);
  assert.deepEqual(got, [["\u05d0"]]);
  backend.pages[0]!.end();
  await until(() => backend.opened.length === 2);
  assert.deepEqual(errors, ["disconnected"]);
  backend.line(1, { type: "snapshot", snapshot: {} });
  await until(() => got.length === 2);
  assert.deepEqual(got[1], { type: "snapshot", snapshot: {} });
  stop();
  await until(() => backend.pages[1]!.signal.aborted);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(errors, ["disconnected"]);
});

test("a watch stops after another error, and when the engine is off", async () => {
  for (const body of [{ code: "not_found", message: "Gone." }, { code: "disconnected", message: "Off.", reason: "off" }]) {
    for (const late of [false, true]) {
      const backend = watchBackend(late ? {} : { refuse: refused(503, body) });
      const errors: EngineError[] = [];
      engineWatch("stream", "open", ["c1"], () => {}, (error) => errors.push(error));
      if (late) {
        await until(() => backend.opened.length === 1);
        backend.line(0, { type: "error", error: body });
      }
      await until(() => errors.length === 1);
      await new Promise((resolve) => setTimeout(resolve, 600));
      assert.equal(calls.length, 2);
      assert.equal(errors[0]!.message, body.message);
    }
  }
});

test("a kept watch opens again after the engine was off or failed, and after nothing else", async () => {
  let refuse: (() => Response) | undefined = refused(503, { code: "disconnected", message: "Off.", reason: "off" });
  const backend = watchBackend({ refuse: () => refuse?.() });
  const got: unknown[] = [];
  const errors: EngineError[] = [];
  const keep = () => keepEngineWatch("a", "watch", [1], (value) => got.push(value), (error: EngineError) => errors.push(error));
  const quiet = () => new Promise((resolve) => setTimeout(resolve, 30));

  const stop = keep();
  await until(() => errors.length === 1);
  refuse = refused(503, { code: "disconnected", message: "Failed.", reason: "failed" });
  engineRunsAgain();
  await until(() => errors.length === 2);
  assert.deepEqual(errors.map(({ reason }) => reason), ["off", "failed"]);
  refuse = undefined;
  await quiet();
  assert.equal(backend.opened.length, 0, "it does not open before the engine runs");
  engineRunsAgain();
  await until(() => backend.opened.length === 1);
  backend.line(0, { type: "value", value: "now" });
  await until(() => got.length === 1);
  engineRunsAgain();
  await quiet();
  assert.equal(backend.opened.length, 1, "a watch that runs stays the only one");
  stop();
  engineRunsAgain();
  await quiet();
  assert.equal(backend.opened.length, 1, "a stopped watch stays closed");

  refuse = refused(403, { code: "refused", message: "No." });
  const stopRefused = keep();
  await until(() => errors.length === 3);
  refuse = undefined;
  engineRunsAgain();
  await quiet();
  assert.equal(backend.opened.length, 1, "a refused watch stays closed");
  stopRefused();
});

test("many watches leave the browser's connections free for the other calls", async () => {
  const backend = watchBackend({ limit: 6 });
  const got: number[] = [];
  const stops = Array.from({ length: 12 }, (_, index) => engineWatch("stream", "open", [`c${index}`], () => got.push(index), () => {}));
  await until(() => backend.opened.length === 12);
  assert.equal(backend.pages.length, 1);
  assert.equal(await engineCall("turns", "stop", "c1"), null);
  backend.line(7, { type: "snapshot" });
  await until(() => got.length === 1);
  assert.deepEqual(got, [7]);
  stops[7]!();
  await until(() => backend.closed.length === 1);
  assert.deepEqual(backend.closed, [backend.opened[7]!.id]);
  assert.equal(backend.pages[0]!.signal.aborted, false);
  for (const stop of stops) stop();
  await until(() => backend.pages[0]!.signal.aborted);
});

test("a caller that fails on one value gets the next one, and the other watches go on", async (context) => {
  const report = context.mock.method(console, "error", () => {});
  const backend = watchBackend();
  const got: string[] = [];
  const stops = [
    engineWatch<number>("threads", "watch", [], (value) => {
      if (value === 1) throw new TypeError("bug");
      got.push(`a${value}`);
    }, () => assert.fail("the connection is good")),
    engineWatch<number>("projects", "watch", [], (value) => got.push(`b${value}`), () => assert.fail("the connection is good")),
  ];
  await until(() => backend.opened.length === 2);
  backend.line(0, { type: "value", value: 1 });
  backend.line(1, { type: "value", value: 1 });
  backend.line(0, { type: "value", value: 2 });
  await until(() => got.length === 2);
  assert.deepEqual(got, ["b1", "a2"]);
  assert.equal(report.mock.callCount(), 1);
  for (const stop of stops) stop();
});

test("a session waits for its id, keeps the order of the calls and ends once", async () => {
  const shell = live();
  let slow = true;
  serve(shell.answer, async () => {
    if (slow) await new Promise((resolve) => setTimeout(resolve, 20));
    slow = false;
    return Response.json({ result: null });
  });
  const events: EngineSessionEvent<unknown>[] = [];
  const session = openEngineSession("terminal", "open", [{ chatId: "c1" }], (event) => events.push(event));
  const writes = Promise.all([session.write("a"), session.write("b")]);
  shell.send('{"type":"session","id":"s-1"}\n{"type":"value","value":"$ "}\n');
  await writes;
  assert.deepEqual(calls.slice(1).map((call) => [call.path, call.body]), [
    ["/local/engine/sessions/s-1/write", { args: ["a"] }],
    ["/local/engine/sessions/s-1/write", { args: ["b"] }],
  ]);
  shell.end();
  await until(() => events.length === 2);
  assert.deepEqual(events, [{ type: "value", value: "$ " }, { type: "end", error: null }]);
});

test("a session that does not open reports it, and its calls fail", async () => {
  serve(refused(409, { code: "unsupported", message: "No sign-in." }));
  const events: EngineSessionEvent<unknown>[] = [];
  const session = openEngineSession("providers", "signIn", ["pi"], (event) => events.push(event));
  await assert.rejects(session.reply({ confirm: true }), { code: "unsupported" });
  assert.equal(events.length, 1);
  assert.equal(events[0]!.type, "end");
});

test("all callers share one chat list, and only local mode reads it", async () => {
  const mode = globalThis as unknown as { localMode: boolean };
  const backend = watchBackend();
  mode.localMode = false;
  watchEngineChats(() => assert.fail("not in local mode"))();
  assert.equal(usesEngine({ chatId: null, model: "codex-cli/gpt" }), false);
  assert.equal(calls.length, 0);

  mode.localMode = true;
  const seen: Array<[string, readonly ChatSummary[]]> = [];
  const stopA = watchEngineChats((chats) => seen.push(["a", chats]));
  await until(() => backend.opened.length === 1);
  backend.line(0, { type: "value", value: [{ id: "c1" }] });
  await until(() => seen.length === 1);
  const stopB = watchEngineChats((chats) => seen.push(["b", chats]));
  assert.equal(seen[1]?.[0], "b");
  assert.equal(backend.opened.length, 1);
  assert.equal(isEngineChat("c1"), true);
  assert.equal(isEngineChat("other"), false);
  assert.equal(usesEngine({ chatId: "c1", model: "openrouter/x" }), true);
  assert.equal(usesEngine({ chatId: "new", model: "codex-cli/gpt" }), true);
  assert.equal(usesEngine({ chatId: "new", model: "openrouter/x" }), false);
  stopA();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(backend.pages[0]!.signal.aborted, false);
  stopB();
  await until(() => backend.pages[0]!.signal.aborted);
});

test("the shared chat list comes back with the engine, and for a new caller", async () => {
  (globalThis as unknown as { localMode: boolean }).localMode = true;
  let refuse: (() => Response) | undefined = refused(503, { code: "disconnected", message: "Off.", reason: "off" });
  const backend = watchBackend({ refuse: () => refuse?.() });
  let ends = 0;
  const seen: unknown[] = [];
  const stopA = watchEngineChats((chats) => seen.push(chats), () => void (ends += 1));
  await until(() => ends === 1);
  refuse = undefined;
  engineRunsAgain();
  await until(() => backend.opened.length === 1);
  backend.line(0, { type: "value", value: [{ id: "c1" }] });
  await until(() => seen.length === 1);

  backend.line(0, { type: "error", error: { code: "disconnected", message: "Failed.", reason: "failed" } });
  await until(() => ends === 2);
  const stopB = watchEngineChats(() => {});
  await until(() => backend.opened.length === 2);
  engineRunsAgain();
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.equal(backend.opened.length, 2, "one list for all callers");
  stopA();
  stopB();
});
