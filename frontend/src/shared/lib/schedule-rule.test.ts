import { test } from "node:test";
import assert from "node:assert/strict";

import {
  applyPreset,
  calendarDay,
  checkTimesOn,
  clockColumns,
  joinClock,
  splitClock,
  pickDay,
  pickWeekday,
  toggleSlot,
  defaultRule,
  localSlot,
  onceRule,
  presetOf,
  scheduleProblem,
  scheduleSummary,
  timeZoneOptions,
  toggleWeekday,
  weekdayNames,
  weekdayOrder,
  withTime,
  workweek,
} from "./schedule-rule.ts";

const base = defaultRule("Europe/Berlin");

test("presets set the frequency and keep the chosen time and zone", () => {
  const at = { ...base, time: "18:30" };
  const weekdays = applyPreset(at, "weekdays", "en");
  assert.deepEqual(weekdays.weekdays, [0, 1, 2, 3, 4]);
  assert.equal(weekdays.frequency, "weekly");
  assert.equal(weekdays.time, "18:30");
  assert.equal(weekdays.timezone, "Europe/Berlin");
  assert.equal(applyPreset({ ...at, every: 3 }, "daily", "en").every, 1);
  assert.equal(applyPreset(weekdays, "weekly", "en").weekdays.length, 1);
});

test("a rule reads back as its preset, or custom once its interval changes", () => {
  for (const preset of ["hourly", "daily", "weekdays", "weekly", "monthly"] as const) {
    assert.equal(presetOf(applyPreset(base, preset, "en"), "en"), preset);
  }
  assert.equal(presetOf({ ...base, every: 2 }, "en"), "custom");
  assert.equal(presetOf({ ...base, weekdays: [1, 3] }, "en"), "weekly");
});

test("weekday toggles stay sorted and unique", () => {
  assert.deepEqual(toggleWeekday([0, 4], 2), [0, 2, 4]);
  assert.deepEqual(toggleWeekday([0, 2, 4], 2), [0, 4]);
});

test("impossible rules are named like the backend refuses them", () => {
  assert.equal(scheduleProblem(base), null);
  assert.equal(
    scheduleProblem({ ...base, weekdays: [] }),
    "continuous_tab.schedule.problem.weekday",
  );
  assert.equal(
    scheduleProblem({ ...base, frequency: "hourly", every: 13 }),
    "continuous_tab.schedule.problem.every",
  );
  assert.equal(scheduleProblem({ ...base, every: 0 }), "continuous_tab.schedule.problem.every");
  assert.equal(scheduleProblem({ ...base, time: "9:00" }), "continuous_tab.schedule.problem.time");
  assert.equal(
    scheduleProblem({ ...base, frequency: "monthly", month_day: 32 }),
    "continuous_tab.schedule.problem.day",
  );
});

test("the summary names the days and time in the active locale", () => {
  assert.deepEqual(scheduleSummary(applyPreset(base, "weekdays", "en-GB"), "en-GB"), {
    key: "continuous_tab.schedule.summary.weekdays",
    params: { time: "09:00" },
  });
  const twoDays = scheduleSummary({ ...base, every: 2, weekdays: [0, 3], time: "14:05" }, "en-US");
  assert.equal(twoDays.key, "continuous_tab.schedule.summary.weekly");
  assert.deepEqual(twoDays.params, { every: 2, days: "Monday and Thursday", time: "2:05 PM" });
  assert.deepEqual(scheduleSummary({ ...base, frequency: "hourly", time: "03:15" }, "en").params, {
    every: 1,
    minute: "15",
  });
  assert.equal(
    scheduleSummary({ ...base, frequency: "monthly", month_day: 31 }, "en").params.day,
    31,
  );
});

test("weekdays and the week's first day follow the locale", () => {
  assert.deepEqual(workweek("en"), [0, 1, 2, 3, 4]);
  assert.deepEqual(workweek("he"), [0, 1, 2, 3, 6]);
  const hebrew = applyPreset(base, "weekdays", "he");
  assert.equal(presetOf(hebrew, "he"), "weekdays");
  assert.equal(presetOf(hebrew, "en"), "weekly");
  assert.equal(scheduleSummary(hebrew, "he").key, "continuous_tab.schedule.summary.weekdays");
  assert.deepEqual(weekdayOrder("he"), [6, 0, 1, 2, 3, 4, 5]);
  assert.deepEqual(weekdayOrder("de"), [0, 1, 2, 3, 4, 5, 6]);
});

test("weekday names start on Monday", () => {
  assert.equal(weekdayNames("en", "long")[0], "Monday");
  assert.equal(weekdayNames("en", "long")[6], "Sunday");
});

test("the current zone is always selectable", () => {
  const zones = timeZoneOptions("Etc/Unknown-Zone");
  assert.equal(zones[0], "Etc/Unknown-Zone");
  assert.ok(timeZoneOptions("UTC").includes("UTC"));
});

const RULE = defaultRule("UTC");
// Monday 19 Oct 2026.
const MON = calendarDay(2026, 9, 19);

test("checkTimesOn follows the worker's weekly phase", () => {
  const rule = { ...RULE, every: 2, weekdays: [0, 2] };
  assert.deepEqual(checkTimesOn(rule, MON, MON), ["09:00"]);
  assert.deepEqual(checkTimesOn(rule, calendarDay(2026, 9, 21), MON), ["09:00"]);
  assert.deepEqual(checkTimesOn(rule, calendarDay(2026, 9, 26), MON), []);
  assert.deepEqual(checkTimesOn(rule, calendarDay(2026, 10, 2), MON), ["09:00"]);
});

test("checkTimesOn lists every hourly time and falls back to the month end", () => {
  assert.equal(checkTimesOn({ ...RULE, frequency: "hourly", every: 6 }, MON, MON).length, 4);
  const monthly = { ...RULE, frequency: "monthly" as const, month_day: 31 };
  assert.deepEqual(checkTimesOn(monthly, calendarDay(2026, 10, 30), MON), ["09:00"]);
  assert.deepEqual(checkTimesOn(monthly, calendarDay(2026, 10, 29), MON), []);
});

test("pickDay turns one date off or on and leaves the repeat alone", () => {
  const weekly = { ...RULE, weekdays: [0, 3] };
  const off = pickDay(weekly, MON, MON);
  assert.deepEqual(off.weekdays, [0, 3]);
  assert.deepEqual(checkTimesOn(off, MON, MON), []);
  assert.deepEqual(checkTimesOn(off, calendarDay(2026, 9, 26), MON), ["09:00"]);
  assert.deepEqual(checkTimesOn(pickDay(off, MON, MON), MON, MON), ["09:00"]);
  const tue = calendarDay(2026, 9, 20);
  assert.deepEqual(checkTimesOn(pickDay(weekly, tue, MON), tue, MON), ["09:00"]);
  const daily = pickWeekday({ ...RULE, frequency: "daily", every: 3 }, 6);
  assert.deepEqual([daily.frequency, daily.every, daily.weekdays], ["weekly", 1, [0, 1, 2, 3, 4, 5]]);
  const hourly = { ...RULE, frequency: "hourly" as const };
  assert.equal(pickDay(hourly, MON, MON), hourly);
});

test("toggleSlot turns single hours off and on, and drops past slots", () => {
  const hourly = { ...RULE, frequency: "hourly" as const, every: 1 };
  const off = toggleSlot(hourly, MON, "10:00", MON);
  assert.equal(checkTimesOn(off, MON, MON).includes("10:00"), false);
  assert.equal(checkTimesOn(off, MON, MON).length, 23);
  assert.equal(checkTimesOn(toggleSlot(off, MON, "10:00", MON), MON, MON).length, 24);
  const later = calendarDay(2026, 9, 21);
  assert.deepEqual(toggleSlot(off, later, "10:00", later).skip, ["2026-10-21T10:00"]);
});

test("the time picker reads the locale's clock and keeps HH:MM on a 24-hour clock", () => {
  const en = clockColumns("21:07", "en-US");
  assert.equal(en.twelveHour, true);
  assert.deepEqual(en.hours.map((h) => h.value), [12, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
  assert.deepEqual(en.periods?.map((p) => p.label), ["AM", "PM"]);
  // An off-step minute stays pickable, in order.
  assert.deepEqual(en.minutes.slice(0, 3).map((m) => m.label), ["00", "05", "07"]);

  const he = clockColumns("09:00", "he");
  assert.equal(he.twelveHour, false);
  assert.equal(he.hours.length, 24);
  assert.equal(he.periods, null);
  assert.equal(he.minutes.length, 12);

  assert.deepEqual(splitClock("00:15", true), { hour: 12, minute: 15, pm: false });
  assert.deepEqual(splitClock("12:30", true), { hour: 12, minute: 30, pm: true });
  assert.equal(joinClock({ hour: 12, minute: 0, pm: false }, true), "00:00");
  assert.equal(joinClock({ hour: 12, minute: 5, pm: true }, true), "12:05");
  assert.equal(joinClock({ hour: 9, minute: 45, pm: true }, true), "21:45");
  assert.equal(joinClock({ hour: 7, minute: 5, pm: true }, false), "07:05");
});

test("a one-time rule is one slot: the date and the time move it", () => {
  const once = onceRule("2099-10-19T09:00", "Europe/Berlin");
  assert.equal(presetOf(once, "en"), "once");
  assert.equal(scheduleProblem(once), null);
  assert.deepEqual(scheduleSummary(once, "en-US"), {
    key: "continuous_tab.schedule.summary.once",
    params: { date: "Oct 19, 2099", time: "9:00 AM" },
  });
  const oct19 = calendarDay(2099, 9, 19);
  assert.deepEqual(checkTimesOn(once, oct19, oct19), ["09:00"]);
  const moved = pickDay(once, calendarDay(2099, 9, 21), oct19);
  assert.deepEqual(moved.extra, ["2099-10-21T09:00"]);
  assert.deepEqual(withTime(moved, "18:30").extra, ["2099-10-21T18:30"]);
  assert.equal(withTime(moved, "18:30").time, "18:30");
  assert.equal(pickWeekday(once, 2), once);
});

test("a one-time rule in the past can't be saved", () => {
  const past = onceRule("2020-01-01T09:00", "UTC");
  assert.equal(scheduleProblem(past), "continuous_tab.schedule.problem.once");
});

test("Once starts at the next slot, and a repeat after it does not keep that slot", () => {
  const once = applyPreset({ ...base, extra: ["2099-01-01T07:00"] }, "once", "en");
  assert.equal(once.extra?.length, 1);
  assert.equal(scheduleProblem(once), null);
  assert.match(once.extra![0]!, /T09:00$/);
  const daily = applyPreset(once, "daily", "en");
  assert.equal(daily.frequency, "daily");
  assert.deepEqual(daily.extra, []);
});

test("a moment shows as the wall clock of the zone", () => {
  const at = new Date("2026-07-01T22:30:00Z");
  assert.equal(localSlot(at, "Europe/Berlin"), "2026-07-02T00:30");
  assert.equal(localSlot(at, "UTC"), "2026-07-01T22:30");
});
