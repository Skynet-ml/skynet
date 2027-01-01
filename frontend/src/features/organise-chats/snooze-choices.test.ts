import assert from "node:assert/strict";
import { test } from "node:test";

import { sameChoice, sortSnoozeChoices, wakesAt, type SnoozeChoice } from "./snooze-choices.ts";

// A Wednesday, 19:30 on the clock of this computer.
const NOW = new Date(2026, 11, 30, 19, 30);
const at = (day: SnoozeChoice & { kind: "at" }) => wakesAt(day, NOW);

test("a choice after some time counts from now", () => {
  assert.equal(wakesAt({ kind: "after", minutes: 90 }, NOW).getTime(), NOW.getTime() + 5_400_000);
});

test("tomorrow and weekdays go over the end of the year", () => {
  assert.deepEqual(at({ kind: "at", day: "tomorrow", time: "09:00" }), new Date(2026, 11, 31, 9));
  assert.deepEqual(at({ kind: "at", day: "monday", time: "09:05" }), new Date(2027, 0, 4, 9, 5));
});

test("the weekday of today is the one next week", () => {
  assert.deepEqual(at({ kind: "at", day: "wednesday", time: "20:00" }), new Date(2027, 0, 6, 20));
});

test("the soonest is first, and one that is over for today is last", () => {
  const today: SnoozeChoice = { kind: "at", day: "today", time: "18:00" };
  const tomorrow: SnoozeChoice = { kind: "at", day: "tomorrow", time: "09:00" };
  const hour: SnoozeChoice = { kind: "after", minutes: 60 };
  const rows = sortSnoozeChoices([today, tomorrow, hour], NOW);
  assert.deepEqual(
    rows.map((row) => row.choice),
    [hour, tomorrow, today],
  );
  assert.deepEqual(
    rows.map((row) => row.passed),
    [false, false, true],
  );
});

test("two equal choices are the same", () => {
  assert.ok(sameChoice({ kind: "after", minutes: 60 }, { kind: "after", minutes: 60 }));
  assert.ok(
    !sameChoice({ kind: "after", minutes: 60 }, { kind: "at", day: "today", time: "18:00" }),
  );
});
