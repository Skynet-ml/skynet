/** The user's own trace server: only entered addresses go to T3. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { WS_METHODS } from "../src/t3.ts";
import { createTraceServer } from "../src/trace-server.ts";

function setup() {
  const calls: Array<[string, unknown]> = [];
  const saved = { otlpTracesUrl: "http://localhost:4318/v1/traces", otlpMetricsUrl: "", otlpLogsUrl: "" };
  const state = { check: {} as object };
  const connection = {
    call: async (tag: string, input: { patch?: { observability: Partial<typeof saved> } }) => {
      calls.push([tag, input]);
      if (tag === WS_METHODS.serverGetSettings) return { observability: saved };
      if (tag === WS_METHODS.serverUpdateSettings) return { observability: { ...saved, ...input.patch!.observability } };
      if (tag === WS_METHODS.serverGetConfig) return { observability: { logsDirectoryPath: "/x", otlpTracesEnabled: false } };
      return state.check;
    },
  };
  return { api: createTraceServer({ connection } as unknown as Context), calls, state };
}

test("read tells the saved addresses and the ones that run now", async () => {
  assert.deepEqual(await setup().api.read(), {
    saved: { traces: "http://localhost:4318/v1/traces", metrics: "", logs: "" },
    running: { traces: "", metrics: "", logs: "" },
  });
});

test("save sends only the changed addresses, and refuses one that is no web address", async () => {
  const { api, calls } = setup();
  const answer = await api.save({ traces: "", logs: " https://logs.test/v1/logs " });
  assert.deepEqual(calls[0], [WS_METHODS.serverUpdateSettings, { patch: { observability: { otlpTracesUrl: "", otlpLogsUrl: "https://logs.test/v1/logs" } } }]);
  assert.deepEqual(answer.saved, { traces: "", metrics: "", logs: "https://logs.test/v1/logs" });
  for (const url of ["file:///etc/passwd", "localhost:4318", "http://"]) await assert.rejects(api.save({ traces: url }), { code: "invalid" });
  await assert.rejects(api.save({ other: "http://a.test" } as object), { code: "invalid" });
  assert.equal(calls.length, 2);
});

test("a check gives one clear state", async () => {
  const { api, calls, state } = setup();
  const check = async (answer: object) => ((state.check = answer), api.check("metrics", "http://a.test/v1/metrics"));
  assert.deepEqual(await check({ _tag: "Accepted", latencyMs: 12.4 }), { state: "connected", milliseconds: 12 });
  assert.deepEqual(await check({ _tag: "Rejected", status: 401 }), { state: "rejected", status: 401 });
  assert.deepEqual(await check({ _tag: "Unreachable", timedOut: true }), { state: "timed_out" });
  assert.deepEqual(await check({ _tag: "Unreachable", timedOut: false }), { state: "unreachable" });
  assert.deepEqual(calls[0], [WS_METHODS.serverCheckOtlpEndpoint, { signal: "metrics", url: "http://a.test/v1/metrics" }]);
});
