import assert from "node:assert/strict";
import { test } from "node:test";

import type { ChatSchedule } from "./chat-schedules";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import * as schedules from "./chat-schedules.ts";

const base: ChatSchedule = {
  id: "s1",
  conversation_id: "c1",
  title: "Check",
  prompt: "Check the build",
  kind: "interval",
  target: "chat",
  interval_seconds: 600,
  rule: null,
  timezone: "UTC",
  status: "active",
  reason: null,
  running: false,
  next_at: "2026-12-23T10:00:00Z",
  last_run_at: null,
  last_conversation_id: null,
  run_count: 0,
  max_runs: 100,
  ends_at: null,
  daily_limit_cents: 500,
  spent_today_cents: 0,
  total_cents: 0,
  cost_unknown: false,
  last_error: null,
  needs_user: false,
  trust_mode: "supervised",
  created_at: "2026-12-23T09:00:00Z",
};

void test("a tool result gives its schedule, as an object or as text", () => {
  assert.equal(schedules.toolSchedule({ schedule: base })?.id, "s1");
  assert.equal(schedules.toolSchedule(JSON.stringify({ schedule: base }))?.id, "s1");
  for (const value of [{ error: "no" }, "not json", null, { schedule: { id: 1 } }]) {
    assert.equal(schedules.toolSchedule(value), null);
  }
});

void test("an interval reads in its largest whole unit", () => {
  assert.deepEqual(schedules.intervalParts(600), { unit: "minutes", count: 10 });
  assert.deepEqual(schedules.intervalParts(5400), { unit: "minutes", count: 90 });
  assert.deepEqual(schedules.intervalParts(7200), { unit: "hours", count: 2 });
  assert.deepEqual(schedules.intervalParts(86_400), { unit: "days", count: 1 });
});

void test("the strip holds this chat's schedules that can still run", () => {
  const all = [
    base,
    { ...base, id: "other", conversation_id: "c2" },
    { ...base, id: "ended", status: "ended" as const },
    { ...base, id: "last", status: "ended" as const, running: true },
  ];
  assert.deepEqual(
    schedules.chatSchedules(all, "c1").map((s) => s.id),
    ["s1", "last"],
  );
});

void test("the next to run comes first, then paused, then ended", () => {
  const all = [
    { ...base, id: "ended", status: "ended" as const },
    { ...base, id: "paused", status: "paused" as const },
    { ...base, id: "late", next_at: "2026-12-24T10:00:00Z" },
    { ...base, id: "soon" },
  ];
  assert.deepEqual(
    schedules.sortSchedules(all).map((s) => s.id),
    ["soon", "late", "paused", "ended"],
  );
});

void test("an unknown reason is not shown", () => {
  assert.equal(schedules.scheduleReason({ ...base, reason: "failures" }), "failures");
  assert.equal(schedules.scheduleReason({ ...base, reason: "later_word" }), null);
});
