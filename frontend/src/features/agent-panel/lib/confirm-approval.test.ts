import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const stubs: Record<string, string> = {
  // No turn is on the local chat engine here; `engine-turns.test.ts` has those.
  "./engine-turns": ["answerEngineApproval", "answerEngineQuestion", "engineChatOf", "isEngineTurn", "joinEngineTurn", "onEngine", "runEngineTurn", "stopEngineSubagent", "stopEngineTurn"].map((name) => `export const ${name} = () => null;`).join(""),
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: 'http://api.test' });",
  "@/shared/lib/sse": "export const readServerSentEvents = async () => {};",
  "@/shared/lib/api":
    "export const announceWalletChange = () => {};" +
    "export const apiUrl = (path) => path;" +
    "export const getApiAuthAccount = () => ''; export const fetchWithAuthRetry = async (url, init) => {" +
    "  globalThis.confirmTestBodies.push(JSON.parse(init.body));" +
    "  globalThis.confirmTestKeepalive = init.keepalive;" +
    "  const step = globalThis.confirmTestSteps?.shift();" +
    "  if (step === 'lost') throw new TypeError('Failed to fetch');" +
    "  if (step) return new Response('{}', { status: step });" +
    "  const body = globalThis.confirmTestResponse ?? { resolved: true };" +
    "  return new Response(JSON.stringify(body), { status: globalThis.confirmTestStatus ?? 200 });" +
    "};",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    if (specifier === "./stream-events" || specifier === "./pending-tool-calls") {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, import.meta.url).href };
    }
    return nextResolve(specifier, context);
  },
});

const bodies: unknown[] = [];
(globalThis as { confirmTestBodies?: unknown[] }).confirmTestBodies = bodies;
const { confirmGeneralistApproval, stopCliSubagent, stopTurn, submitUserInput } = await import("./stream.ts");

void test("the confirm sends the chat scope and the note only when they are set", async () => {
  assert.equal(await confirmGeneralistApproval("a", true), true);
  assert.equal(await confirmGeneralistApproval("b", true, "local", { scope: "conversation" }), true);
  assert.equal(await confirmGeneralistApproval("c", false, "local", { note: "Archive it" }), true);
  assert.deepEqual(bodies, [
    { call_id: "a", approved: true },
    { call_id: "b", approved: true, scope: "conversation" },
    { call_id: "c", approved: false, note: "Archive it" },
  ]);
});

void test("a subagent stop is cancelled only when confirmed, and fails only when nothing confirmed it", async () => {
  const g = globalThis as { confirmTestStatus?: number; confirmTestResponse?: unknown };
  const stop = async (status: number, outcome?: string) => {
    g.confirmTestStatus = status;
    g.confirmTestResponse = outcome ? { outcome } : undefined;
    return stopCliSubagent("s1");
  };
  assert.equal(await stop(200, "cancelled"), "cancelled");
  // The subagent ended before the stop arrived: nothing is left to stop, so the turn goes on.
  assert.equal(await stop(200, "completed"), "ended");
  assert.equal(await stop(200, "failed"), "ended");
  assert.equal(await stop(404), "unknown", "no such work: only a turn's own stop may read it as ended");
  assert.equal(await stop(409), "failed");
  assert.equal(await stop(500), "failed");
  bodies.length = 0;
  g.confirmTestStatus = 200;
  await stopCliSubagent("s1", "local", "c1");
  assert.deepEqual(bodies, [{ call_id: "s1", conversation_id: "c1" }], "a chat id reaches work that a call left running");
  g.confirmTestStatus = undefined;
  delete g.confirmTestResponse;
});

void test("a turn's stop names the turn, and a failed stop does not throw", async () => {
  const g = globalThis as { confirmTestStatus?: number };
  bodies.length = 0;
  await stopTurn("k1");
  assert.deepEqual(bodies, [{ steer_key: "k1" }]);
  g.confirmTestStatus = 500;
  await stopTurn("k1");
  g.confirmTestStatus = undefined;
});

void test("an answer to a question the CLI no longer waits for is not reported as sent", async () => {
  const answer = async (status: number) => {
    (globalThis as { confirmTestStatus?: number }).confirmTestStatus = status;
    return submitUserInput("q1", { a: ["yes"] });
  };
  assert.equal(await answer(200), "sent");
  // The question timed out or another window answered it, so the chat must send the answer as a message.
  assert.equal(await answer(404), "gone");
  assert.equal(await answer(500), "failed");
  (globalThis as { confirmTestStatus?: number }).confirmTestStatus = undefined;
});

void test("an answer whose response got lost asks the server again before it counts as failed", async () => {
  const g = globalThis as { confirmTestSteps?: unknown[]; confirmTestKeepalive?: boolean };
  const answer = async (...steps: unknown[]) => {
    g.confirmTestSteps = steps;
    bodies.length = 0;
    const outcome = await submitUserInput("q1", { a: ["yes"] });
    return [outcome, bodies.length];
  };
  // The server answers a repeat of the same answers with "resolved", so nothing goes twice.
  assert.deepEqual(await answer("lost", 200), ["sent", 2]);
  assert.deepEqual(await answer(502, 200), ["sent", 2]);
  assert.deepEqual(await answer("lost", 404), ["gone", 2]);
  assert.deepEqual(await answer("lost", "lost"), ["failed", 2]);
  // A refusal is a known result.
  assert.deepEqual(await answer(403), ["failed", 1]);
  delete g.confirmTestSteps;
});

void test("an answer names its stored files only when it has some", async () => {
  bodies.length = 0;
  await submitUserInput("q1", { a: [] }, "local", { a: ["m1"] });
  await submitUserInput("q1", { a: ["yes"] }, "local", {});
  assert.deepEqual(bodies, [
    { call_id: "q1", answers: { a: [] }, attachments: { a: ["m1"] } },
    { call_id: "q1", answers: { a: ["yes"] } },
  ]);
});

void test("an answer outlives a closed tab, unless its body is too big for that", async () => {
  const g = globalThis as { confirmTestKeepalive?: boolean };
  await submitUserInput("q1", { a: ["yes"] });
  assert.equal(g.confirmTestKeepalive, true);
  await submitUserInput("q1", { a: ["y".repeat(70_000)] });
  assert.equal(g.confirmTestKeepalive, false);
});
