import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: 'http://api.test' });",
  "@/shared/lib/sse": "export const readServerSentEvents = async () => {};",
  "@/shared/lib/api":
    "export const announceWalletChange = () => {};" +
    "export const apiUrl = (path) => path;" +
    "export const fetchWithAuthRetry = async (url, init) => {" +
    "  globalThis.confirmTestBodies.push(JSON.parse(init.body));" +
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

void test("an answer to a question the CLI no longer waits for does not bring the card back", async () => {
  const answer = async (status: number) => {
    (globalThis as { confirmTestStatus?: number }).confirmTestStatus = status;
    return submitUserInput("q1", { a: ["yes"] });
  };
  assert.equal(await answer(200), true);
  // The question timed out or another window answered it: the card stays closed.
  assert.equal(await answer(404), true);
  assert.equal(await answer(500), false);
  (globalThis as { confirmTestStatus?: number }).confirmTestStatus = undefined;
});
