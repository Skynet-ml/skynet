import assert from "node:assert/strict";
import { test } from "node:test";

import { appendPulse, PULSE_LOG_LIMIT, pulseKeysAfter, type AgentPulse } from "./agent-pulse.ts";

test("keys of several writes in one batch all survive", () => {
  let log: AgentPulse[] = [];
  log = appendPulse(log, ["job_name", "task_objective", "task_background"]);
  log = appendPulse(log, ["screen_notes"]);
  log = appendPulse(log, ["task_objective"]);
  assert.deepEqual(pulseKeysAfter(log, 0), ["job_name", "task_objective", "task_background", "screen_notes"]);
});

test("only writes after the applied tick count", () => {
  let log: AgentPulse[] = [];
  log = appendPulse(log, ["job_name"]);
  log = appendPulse(log, ["repository"]);
  assert.deepEqual(pulseKeysAfter(log, 1), ["repository"]);
  assert.deepEqual(pulseKeysAfter(log, 2), []);
});

test("the log keeps the newest entries and keeps counting ticks", () => {
  let log: AgentPulse[] = [];
  for (let i = 0; i < PULSE_LOG_LIMIT + 5; i++) log = appendPulse(log, [`k${i}`]);
  assert.equal(log.length, PULSE_LOG_LIMIT);
  assert.equal(log.at(-1)?.tick, PULSE_LOG_LIMIT + 5);
  assert.deepEqual(pulseKeysAfter(log, PULSE_LOG_LIMIT + 4), [`k${PULSE_LOG_LIMIT + 4}`]);
});
