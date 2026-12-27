"use client";

import * as React from "react";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { AppDatePicker, toISODate } from "@/shared/ui/app-date-picker";
import { Segmented } from "@/shared/ui/segmented";

/** A fixed look-back preset. `all` drops the lower bound. */
export type PresetRange = "7d" | "30d" | "90d" | "all";
/** The selected window: a preset, or a user-picked `custom` from/to range. */
export type RangeKey = PresetRange | "custom";

export const RANGE_DAYS: Record<PresetRange, number | null> = { "7d": 7, "30d": 30, "90d": 90, all: null };

const RANGE_LABEL: Record<RangeKey, MessageKey> = {
  "7d": "usage.range.7d",
  "30d": "usage.range.30d",
  "90d": "usage.range.90d",
  all: "usage.range.all",
  custom: "usage.range.custom",
};

/** One preset of the range filter: its value, its label and its look-back in days (`null` drops the lower bound). */
export interface RangePreset<P extends string> {
  value: P;
  label: string;
  days: number | null;
}

/** The default presets: 7, 30 and 90 days, and all time. */
function defaultPresets(): Array<RangePreset<PresetRange>> {
  return (Object.keys(RANGE_DAYS) as PresetRange[]).map((value) => ({
    value,
    label: msg(RANGE_LABEL[value]),
    days: RANGE_DAYS[value],
  }));
}

/** Move a YYYY-MM-DD day by a number of days. */
function shiftDay(iso: string, days: number): string {
  return new Date(Date.parse(`${iso}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);
}

/**
 * The picker bounds that keep a from/to range at most `maxDays` days long, both days included.
 *
 * Args:
 *   from: The first day, or null.
 *   to: The last day, or null.
 *   today: Today; the last day never goes past it.
 *   maxDays: The longest range in days.
 *
 * Returns:
 *   The earliest first day (null with no last day) and the latest last day.
 */
export function spanBounds(
  from: string | null,
  to: string | null,
  today: string,
  maxDays: number,
): { fromMin: string | null; toMax: string } {
  const toMax = from ? shiftDay(from, maxDays - 1) : today;
  return { fromMin: to ? shiftDay(to, 1 - maxDays) : null, toMax: toMax < today ? toMax : today };
}

/** Move the first day up so a from/to range is at most `maxDays` days long; the last day stays. */
export function clampSpan(
  from: string | null,
  to: string | null,
  maxDays: number,
): [string | null, string | null] {
  if (!from || !to || shiftDay(from, maxDays - 1) >= to) return [from, to];
  return [shiftDay(to, 1 - maxDays), to];
}

/**
 * The date window filter (wallet usage, dashboard analytics, local CLI usage): the presets span the full width,
 * with a from/to pair under them. A picked day turns the window into a custom range.
 */
export function RangePicker<P extends string = PresetRange>({
  range,
  customFrom,
  customTo,
  presets: presetsProp,
  maxSpanDays,
  onPreset,
  onCustom,
}: {
  range: P | "custom";
  customFrom: string | null;
  customTo: string | null;
  presets?: ReadonlyArray<RangePreset<P>>;
  /** The longest from/to range in days, both days included; absent sets no limit. */
  maxSpanDays?: number;
  onPreset: (range: P) => void;
  onCustom: (from: string | null, to: string | null) => void;
}) {
  const [now] = React.useState(() => Date.now());
  const todayIso = toISODate(new Date(now));
  const presets = presetsProp ?? (defaultPresets() as unknown as Array<RangePreset<P>>);
  const preset = range === "custom" ? undefined : presets.find((item) => item.value === range);
  // A preset shows its own bounds, so a picked day keeps the other one.
  const days = preset?.days ?? null;
  const from =
    range === "custom"
      ? customFrom
      : days == null
        ? null
        : toISODate(new Date(now - days * 86_400_000));
  const to = range === "custom" ? customTo : todayIso;
  const bounds = maxSpanDays ? spanBounds(from, to, todayIso, maxSpanDays) : null;
  return (
    <div className="flex w-full flex-col gap-2">
      <Segmented
        options={presets.map(({ value, label }) => ({ value, label }))}
        value={range === "custom" ? null : range}
        onChange={onPreset}
        size="sm"
        fitLabels
        className="w-full"
        label={msg("usage.range.label")}
      />
      <div className="grid grid-cols-2 gap-2">
        <AppDatePicker
          value={from}
          onChange={(next) => onCustom(next, to)}
          min={bounds?.fromMin}
          max={to ?? todayIso}
          ariaLabel={msg("usage.range.from")}
          placeholder={msg("usage.range.from")}
        />
        <AppDatePicker
          value={to}
          onChange={(next) => onCustom(from, next)}
          min={from}
          max={bounds?.toMax ?? todayIso}
          ariaLabel={msg("usage.range.to")}
          placeholder={msg("usage.range.to")}
        />
      </div>
    </div>
  );
}
