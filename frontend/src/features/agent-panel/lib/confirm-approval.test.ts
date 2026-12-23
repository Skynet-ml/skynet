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
    if (specifier === "./stream-events") {
      return { shortCircuit: true, url: new URL("./stream-events.ts", import.meta.url).href };
    }
    return nextResolve(specifier, context);
  },
});

const bodies: unknown[] = [];
(globalThis as { confirmTestBodies?: unknown[] }).confirmTestBodies = bodies;
const { confirmGeneralistApproval, stopCliSubagent, submitUserInput } = await import("./stream.ts");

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
  assert.equal(await stop(404), "ended");
  assert.equal(await stop(409), "failed");
  assert.equal(await stop(500), "failed");
  delete g.confirmTestResponse;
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
