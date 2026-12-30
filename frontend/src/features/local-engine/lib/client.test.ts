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
  "./client": new URL("./client.ts", import.meta.url).href,
};
registerHooks({
  resolve: (specifier, context, nextResolve) =>
    stubs[specifier] ? { shortCircuit: true, url: stubs[specifier] } : nextResolve(specifier, context),
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { engineCall, engineWatch, openEngineSession, startEngineTurn } = await import("./client.ts");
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
  const first = live();
  const second = live();
  serve(first.answer, second.answer);
  const got: unknown[] = [];
  const errors: string[] = [];
  const stop = engineWatch("threads", "watch", [], (value) => got.push(value), (error) => errors.push(error.code));
  first.send('{"type":"heartbeat"}\n{"type":"value","va');
  first.send('lue":["\u05d0"]}\n');
  await until(() => got.length === 1);
  assert.deepEqual(got, [["\u05d0"]]);
  first.end();
  await until(() => calls.length === 2);
  assert.deepEqual(errors, ["disconnected"]);
  second.send('{"type":"snapshot","snapshot":{}}\n');
  await until(() => got.length === 2);
  assert.deepEqual(got[1], { type: "snapshot", snapshot: {} });
  stop();
  assert.ok(calls[1]!.signal!.aborted);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(errors, ["disconnected"]);
});

test("a watch stops after another error, and when the engine is off", async () => {
  for (const body of [{ code: "not_found", message: "Gone." }, { code: "disconnected", message: "Off.", reason: "off" }]) {
    serve(refused(503, body));
    const errors: EngineError[] = [];
    engineWatch("stream", "open", ["c1"], () => {}, (error) => errors.push(error));
    await until(() => errors.length === 1);
    await new Promise((resolve) => setTimeout(resolve, 600));
    assert.equal(calls.length, 1);
    assert.equal(errors[0]!.message, body.message);
  }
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
  const list = live();
  serve(list.answer);
  mode.localMode = false;
  watchEngineChats(() => assert.fail("not in local mode"))();
  assert.equal(usesEngine({ chatId: null, model: "codex-cli/gpt" }), false);
  assert.equal(calls.length, 0);

  mode.localMode = true;
  const seen: Array<[string, readonly ChatSummary[]]> = [];
  const stopA = watchEngineChats((chats) => seen.push(["a", chats]));
  list.send('{"type":"value","value":[{"id":"c1"}]}\n');
  await until(() => seen.length === 1);
  const stopB = watchEngineChats((chats) => seen.push(["b", chats]));
  assert.equal(seen[1]?.[0], "b");
  assert.equal(calls.length, 1);
  assert.equal(isEngineChat("c1"), true);
  assert.equal(isEngineChat("other"), false);
  assert.equal(usesEngine({ chatId: "c1", model: "openrouter/x" }), true);
  assert.equal(usesEngine({ chatId: "new", model: "codex-cli/gpt" }), true);
  assert.equal(usesEngine({ chatId: "new", model: "openrouter/x" }), false);
  stopA();
  assert.equal(calls[0]!.signal!.aborted, false);
  stopB();
  assert.equal(calls[0]!.signal!.aborted, true);
});
