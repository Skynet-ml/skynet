/*
 * Pure helpers for a continuous plan's schedule editor: one-click presets,
 * the checks that mirror the backend's ScheduleRule, and the plain-language
 * summary ("Every weekday at 09:00") as a message key with its parameters.
 */

import type { ScheduleFrequency, ScheduleRule } from "@/shared/types/continuous";

/** Longest interval per frequency; matches `MAX_EVERY` in `continuous_schedule.py`. */
export const MAX_EVERY: Record<ScheduleFrequency, number> = {
  hourly: 12,
  daily: 30,
  weekly: 8,
  monthly: 12,
  once: 1,
};

/** The units of a rule that repeats. */
export type RepeatFrequency = Exclude<ScheduleFrequency, "once">;

export const FREQUENCIES: readonly RepeatFrequency[] = ["hourly", "daily", "weekly", "monthly"];

/** Monday = 0, as the backend counts. */
const WEEKDAYS: readonly number[] = [0, 1, 2, 3, 4, 5, 6];
const MONDAY_TO_FRIDAY = [0, 1, 2, 3, 4];

interface WeekInfo {
  firstDay: number;
  weekend: number[];
}

/** The locale's week (ISO days, Monday = 1), or null where the engine can't say. */
function weekInfo(locale: string): WeekInfo | null {
  try {
    const maximized = new Intl.Locale(locale).maximize() as Intl.Locale & {
      getWeekInfo?: () => WeekInfo;
      weekInfo?: WeekInfo;
    };
    return maximized.getWeekInfo?.() ?? maximized.weekInfo ?? null;
  } catch {
    return null;
  }
}

/** The locale's working days (Sunday to Thursday in Israel), Monday = 0, sorted. */
export function workweek(locale: string): number[] {
  const weekend = weekInfo(locale)?.weekend;
  if (!weekend?.length) return MONDAY_TO_FRIDAY;
  return WEEKDAYS.filter((day) => !weekend.includes(day + 1));
}

/** Weekdays in the order the locale's calendar shows them. */
export function weekdayOrder(locale: string): number[] {
  const first = (weekInfo(locale)?.firstDay ?? 1) - 1;
  return WEEKDAYS.map((offset) => (first + offset) % 7);
}

export type SchedulePreset =
  | "hourly"
  | "daily"
  | "weekdays"
  | "weekly"
  | "monthly"
  | "once"
  | "custom";
export const PRESETS: readonly SchedulePreset[] = [
  "hourly",
  "daily",
  "weekdays",
  "weekly",
  "monthly",
  "once",
  "custom",
];

/** The choices for a schedule that must go on repeating. */
export const REPEATING_PRESETS = PRESETS.filter((preset) => preset !== "once");

/** A weekly check on Monday at 09:00 in the viewer's zone. */
export function defaultRule(timezone: string): ScheduleRule {
  return { frequency: "weekly", every: 1, time: "09:00", weekdays: [0], month_day: 1, timezone };
}

/** The rule a preset gives, keeping the time and zone the owner already picked. */
export function applyPreset(
  rule: ScheduleRule,
  preset: SchedulePreset,
  locale: string,
): ScheduleRule {
  // The slot of a one-time rule is not an added check of the repeat that takes its place.
  const base = {
    ...rule,
    every: 1,
    ...(rule.frequency === "once" && preset !== "once" ? { extra: [] } : {}),
  };
  switch (preset) {
    case "hourly":
      return { ...base, frequency: "hourly" };
    case "daily":
      return { ...base, frequency: "daily" };
    case "weekdays":
      return { ...base, frequency: "weekly", weekdays: workweek(locale) };
    case "weekly":
      return {
        ...base,
        frequency: "weekly",
        weekdays: rule.weekdays.length === 1 ? rule.weekdays : [0],
      };
    case "monthly":
      return { ...base, frequency: "monthly" };
    case "once":
      return rule.frequency === "once"
        ? rule
        : { ...base, frequency: "once", skip: [], extra: [nextSlot(rule)] };
    default:
      return rule;
  }
}

function sameDays(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((day, i) => day === b[i]);
}

/** Which preset a rule matches, or `custom`. */
export function presetOf(rule: ScheduleRule, locale: string): SchedulePreset {
  if (rule.every !== 1) return "custom";
  if (rule.frequency === "weekly") {
    if (sameDays(rule.weekdays, workweek(locale))) return "weekdays";
    return "weekly";
  }
  return rule.frequency;
}

/** Add or remove a weekday, keeping the list sorted. */
export function toggleWeekday(days: number[], day: number): number[] {
  return days.includes(day) ? days.filter((d) => d !== day) : [...days, day].sort((a, b) => a - b);
}

export type ScheduleProblem =
  | "continuous_tab.schedule.problem.weekday"
  | "continuous_tab.schedule.problem.every"
  | "continuous_tab.schedule.problem.day"
  | "continuous_tab.schedule.problem.time"
  | "continuous_tab.schedule.problem.once";

/** Why a rule can't be saved, as a UI message key; null when it can. */
export function scheduleProblem(rule: ScheduleRule): ScheduleProblem | null {
  if (!Number.isInteger(rule.every) || rule.every < 1 || rule.every > MAX_EVERY[rule.frequency]) {
    return "continuous_tab.schedule.problem.every";
  }
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(rule.time)) return "continuous_tab.schedule.problem.time";
  if (rule.frequency === "weekly" && rule.weekdays.length === 0) {
    return "continuous_tab.schedule.problem.weekday";
  }
  if (
    rule.frequency === "monthly" &&
    (!Number.isInteger(rule.month_day) || rule.month_day < 1 || rule.month_day > 31)
  ) {
    return "continuous_tab.schedule.problem.day";
  }
  if (rule.frequency === "once" && !(onceSlot(rule) > localSlot(new Date(), rule.timezone))) {
    return "continuous_tab.schedule.problem.once";
  }
  return null;
}

/** Name each weekday in the active locale, Monday first. */
export function weekdayNames(locale: string, width: "narrow" | "short" | "long"): string[] {
  const format = new Intl.DateTimeFormat(locale, { weekday: width, timeZone: "UTC" });
  // 2024-01-01 was a Monday.
  return WEEKDAYS.map((day) => format.format(new Date(Date.UTC(2024, 0, 1 + day))));
}

/** Render an HH:MM wall-clock time in the active locale's style (09:00 or 9:00 AM). */
export function formatClock(time: string, locale: string): string {
  const [hour, minute] = time.split(":").map(Number);
  return new Intl.DateTimeFormat(locale, { timeStyle: "short", timeZone: "UTC" }).format(
    new Date(Date.UTC(2024, 0, 1, hour, minute)),
  );
}

const two = (n: number) => String(n).padStart(2, "0");

/** A "HH:MM" time as the columns of a time picker read it. */
export interface ClockParts {
  /** 0–23 on a 24-hour clock, or 1–12 on a 12-hour clock. */
  hour: number;
  minute: number;
  pm: boolean;
}

/** Split "HH:MM" into picker columns. */
export function splitClock(time: string, twelveHour: boolean): ClockParts {
  const hour = Number(time.slice(0, 2));
  const minute = Number(time.slice(3, 5));
  if (!twelveHour) return { hour, minute, pm: hour >= 12 };
  return { hour: hour % 12 || 12, minute, pm: hour >= 12 };
}

/** Join picker columns back into "HH:MM" on a 24-hour clock. */
export function joinClock(parts: ClockParts, twelveHour: boolean): string {
  const hour = twelveHour ? (parts.hour % 12) + (parts.pm ? 12 : 0) : parts.hour;
  return `${two(hour)}:${two(parts.minute)}`;
}

/**
 * The choices for each time picker column in this locale: hours on the
 * locale's own clock, minutes in five-minute steps (plus the current minute
 * when it is off that step), and the locale's AM and PM names on a 12-hour clock.
 */
export function clockColumns(time: string, locale: string) {
  const twelveHour = ["h11", "h12"].includes(
    new Intl.DateTimeFormat(locale, { hour: "numeric" }).resolvedOptions().hourCycle ?? "",
  );
  const current = Number(time.slice(3, 5));
  const steps = Array.from({ length: 12 }, (_, i) => i * 5);
  const minutes = steps.includes(current) ? steps : [...steps, current].sort((a, b) => a - b);
  const period = (hour: number) =>
    new Intl.DateTimeFormat(locale, { hour: "numeric", hour12: true, timeZone: "UTC" })
      .formatToParts(new Date(Date.UTC(2024, 0, 1, hour)))
      .find((part) => part.type === "dayPeriod")?.value ?? (hour < 12 ? "AM" : "PM");
  const names = new Intl.DisplayNames(locale, { type: "dateTimeField" });
  return {
    twelveHour,
    hours: (twelveHour ? [12, ...Array.from({ length: 11 }, (_, i) => i + 1)] : Array.from({ length: 24 }, (_, i) => i)).map(
      (hour) => ({ value: hour, label: twelveHour ? String(hour) : two(hour) }),
    ),
    minutes: minutes.map((minute) => ({ value: minute, label: two(minute) })),
    periods: twelveHour
      ? [
          { value: 0, label: period(9) },
          { value: 1, label: period(21) },
        ]
      : null,
    labels: {
      hour: names.of("hour") ?? "hour",
      minute: names.of("minute") ?? "minute",
      period: names.of("dayPeriod") ?? "AM/PM",
    },
  };
}

export interface ScheduleSummary {
  key:
    | "continuous_tab.schedule.summary.hourly"
    | "continuous_tab.schedule.summary.daily"
    | "continuous_tab.schedule.summary.weekdays"
    | "continuous_tab.schedule.summary.weekly"
    | "continuous_tab.schedule.summary.monthly"
    | "continuous_tab.schedule.summary.once";
  params: Record<string, string | number>;
}

/** The rule in words, as a message key and its parameters. */
export function scheduleSummary(rule: ScheduleRule, locale: string): ScheduleSummary {
  const time = formatClock(rule.time, locale);
  const every = rule.every;
  switch (rule.frequency) {
    case "hourly":
      return {
        key: "continuous_tab.schedule.summary.hourly",
        params: { every, minute: rule.time.slice(3) },
      };
    case "daily":
      return { key: "continuous_tab.schedule.summary.daily", params: { every, time } };
    case "weekly": {
      if (every === 1 && sameDays(rule.weekdays, workweek(locale))) {
        return { key: "continuous_tab.schedule.summary.weekdays", params: { time } };
      }
      const names = weekdayNames(locale, rule.weekdays.length > 2 ? "short" : "long");
      const days = new Intl.ListFormat(locale, { style: "long", type: "conjunction" }).format(
        rule.weekdays.map((day) => names[day]!),
      );
      return { key: "continuous_tab.schedule.summary.weekly", params: { every, days, time } };
    }
    case "once": {
      const [day = "", at = rule.time] = onceSlot(rule).split("T");
      const date = day
        ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(
            new Date(`${day}T00:00:00Z`),
          )
        : "—";
      return {
        key: "continuous_tab.schedule.summary.once",
        params: { date, time: formatClock(at, locale) },
      };
    }
    default:
      return {
        key: "continuous_tab.schedule.summary.monthly",
        params: { every, day: rule.month_day, time },
      };
  }
}

/** The viewer's own IANA zone, falling back to UTC. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** Every zone the browser knows, with `current` first so it is always selectable. */
export function timeZoneOptions(current: string): string[] {
  const supported =
    typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  const zones = supported.includes("UTC") ? supported : ["UTC", ...supported];
  return zones.includes(current) ? zones : [current, ...zones];
}

/** A calendar date with no time or zone, held as UTC midnight so day arithmetic is exact. */
export function calendarDay(year: number, month: number, day: number): Date {
  return new Date(Date.UTC(year, month, day));
}

/** Today's date in a time zone, so the calendar opens on the plan's own today. */
export function todayIn(timezone: string): Date {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value);
  return calendarDay(get("year"), get("month") - 1, get("day"));
}

/** A moment as the wall clock of a time zone shows it: a `YYYY-MM-DDTHH:MM` slot. */
export function localSlot(at: Date, timezone: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(at);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
}

/** The one slot of a one-time rule; empty when it has none. */
function onceSlot(rule: ScheduleRule): string {
  return rule.extra?.[0] ?? "";
}

/** A rule that runs once at a slot. */
export function onceRule(slot: string, timezone: string): ScheduleRule {
  return {
    ...defaultRule(timezone),
    frequency: "once",
    time: slot.slice(11),
    extra: [slot],
  };
}

/** The next slot with the rule's time: today, or tomorrow when that time passed. */
function nextSlot(rule: ScheduleRule): string {
  const today = todayIn(rule.timezone);
  const slot = `${dateKey(today)}T${rule.time}`;
  if (slot > localSlot(new Date(), rule.timezone)) return slot;
  return `${dateKey(new Date(today.getTime() + DAY_MS))}T${rule.time}`;
}

/** The rule at another time of day; a one-time rule keeps its date. */
export function withTime(rule: ScheduleRule, time: string): ScheduleRule {
  const slot = onceSlot(rule);
  if (rule.frequency !== "once" || !slot) return { ...rule, time };
  return { ...rule, time, extra: [`${slot.slice(0, 10)}T${time}`] };
}

/** Monday = 0, matching the rule's weekday numbers. */
export function weekdayOf(day: Date): number {
  return (day.getUTCDay() + 6) % 7;
}

const DAY_MS = 86_400_000;

function daysBetween(from: Date, to: Date): number {
  return Math.round((to.getTime() - from.getTime()) / DAY_MS);
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** A calendar date as `YYYY-MM-DD`. */
function dateKey(day: Date): string {
  return `${day.getUTCFullYear()}-${pad(day.getUTCMonth() + 1)}-${pad(day.getUTCDate())}`;
}

function slotsOn(slots: string[] | undefined, day: Date): Set<string> {
  const prefix = `${dateKey(day)}T`;
  return new Set((slots ?? []).filter((s) => s.startsWith(prefix)).map((s) => s.slice(prefix.length)));
}

/**
 * The HH:MM times a rule checks on one date, counted from `anchor` the way
 * the worker counts them (`_day_times` in `continuous_schedule.py`), with
 * single checks turned off or added on that date.
 */
export function checkTimesOn(rule: ScheduleRule, day: Date, anchor: Date): string[] {
  const skipped = slotsOn(rule.skip, day);
  const added = slotsOn(rule.extra, day);
  const repeat = repeatTimesOn(rule, day, anchor).filter((t) => !skipped.has(t));
  return [...new Set([...repeat, ...added])].sort();
}

/** The HH:MM times the repeat alone checks on one date. */
function repeatTimesOn(rule: ScheduleRule, day: Date, anchor: Date): string[] {
  if (rule.frequency === "once") return [];
  const [hour = 0, minute = 0] = rule.time.split(":").map(Number);
  const at = [`${pad(hour)}:${pad(minute)}`];
  const offset = daysBetween(anchor, day);
  const mod = (n: number) => ((n % rule.every) + rule.every) % rule.every;
  if (rule.frequency === "hourly") {
    const times: string[] = [];
    for (let h = 0; h < 24; h++) if (mod(offset * 24 + h - hour) === 0) times.push(`${pad(h)}:${pad(minute)}`);
    return times;
  }
  if (rule.frequency === "daily") return mod(offset) === 0 ? at : [];
  if (rule.frequency === "weekly") {
    const anchorMonday = daysBetween(calendarDay(1970, 0, 5), anchor) - weekdayOf(anchor);
    const week = Math.floor((daysBetween(calendarDay(1970, 0, 5), day) - anchorMonday) / 7);
    return rule.weekdays.includes(weekdayOf(day)) && mod(week) === 0 ? at : [];
  }
  const months = (day.getUTCFullYear() - anchor.getUTCFullYear()) * 12 + day.getUTCMonth() - anchor.getUTCMonth();
  if (mod(months) !== 0) return [];
  const last = new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth() + 1, 0)).getUTCDate();
  return day.getUTCDate() === Math.min(rule.month_day, last) ? at : [];
}

/** Sorted, unique slots from `today` on, so turned-off past checks don't pile up. */
function keepSlots(slots: Iterable<string>, today: Date): string[] {
  const from = dateKey(today);
  return [...new Set(slots)].filter((s) => s >= from).sort();
}

/**
 * The rule after one check slot (a date and an HH:MM time) is clicked: a
 * check the repeat makes is turned off for that slot only, a turned-off one
 * comes back, and a slot the repeat skips gets a single added check.
 */
export function toggleSlot(rule: ScheduleRule, day: Date, time: string, today: Date): ScheduleRule {
  const slot = `${dateKey(day)}T${time}`;
  const skip = new Set(rule.skip ?? []);
  const extra = new Set(rule.extra ?? []);
  if (repeatTimesOn(rule, day, today).includes(time)) {
    if (skip.has(slot)) skip.delete(slot);
    else skip.add(slot);
  } else if (extra.has(slot)) {
    extra.delete(slot);
  } else {
    extra.add(slot);
  }
  return { ...rule, skip: keepSlots(skip, today), extra: keepSlots(extra, today) };
}

/**
 * The rule after a date is clicked in the calendar: that date's checks turn
 * off, or a date with none gets one at the rule's time. Weekdays and other
 * dates stay as they are. Hourly rules pick single hours in a clock instead.
 * A one-time rule moves to that date.
 */
export function pickDay(rule: ScheduleRule, day: Date, today: Date): ScheduleRule {
  if (rule.frequency === "hourly") return rule;
  if (rule.frequency === "once") return { ...rule, extra: [`${dateKey(day)}T${rule.time}`] };
  const times = checkTimesOn(rule, day, today);
  if (times.length === 0) {
    return toggleSlot(rule, day, rule.time, today);
  }
  return times.reduce((next, time) => toggleSlot(next, day, time, today), rule);
}

/** The rule after a weekday is clicked: every day but that one, or that day toggled. */
export function pickWeekday(rule: ScheduleRule, weekday: number): ScheduleRule {
  if (rule.frequency !== "daily" && rule.frequency !== "weekly") return rule;
  const days = rule.frequency === "daily" ? [...WEEKDAYS] : rule.weekdays;
  const every = rule.frequency === "daily" ? 1 : rule.every;
  return { ...rule, frequency: "weekly", every, weekdays: toggleWeekday(days, weekday) };
}
