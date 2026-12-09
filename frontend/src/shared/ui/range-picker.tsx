"use client";

import * as React from "react";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { AppDatePicker, toISODate } from "@/shared/ui/app-date-picker";
import { CalendarBlank } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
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

/** Format a YYYY-MM-DD day for the range tooltip, or the raw string when it does not parse. */
function formatRangeDay(iso: string, locale: string): string {
  const day = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(day.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(day);
}

/**
 * One calendar button for a date window (wallet usage, dashboard analytics). Its popover holds the presets and
 * a from/to pair; a picked day turns the window into a custom range.
 */
export function RangePicker({
  range,
  customFrom,
  customTo,
  locale,
  onPreset,
  onCustom,
}: {
  range: RangeKey;
  customFrom: string | null;
  customTo: string | null;
  locale: string;
  onPreset: (range: PresetRange) => void;
  onCustom: (from: string | null, to: string | null) => void;
}) {
  const [now] = React.useState(() => Date.now());
  const todayIso = toISODate(new Date(now));
  // A preset shows its own bounds, so a picked day keeps the other one.
  const days = range === "custom" ? null : RANGE_DAYS[range];
  const from =
    range === "custom"
      ? customFrom
      : days == null
        ? null
        : toISODate(new Date(now - days * 86_400_000));
  const to = range === "custom" ? customTo : todayIso;
  const current =
    range === "custom"
      ? `${from ? formatRangeDay(from, locale) : "…"} – ${to ? formatRangeDay(to, locale) : "…"}`
      : msg(RANGE_LABEL[range]);
  const tip = msg("usage.range.current", { range: current });
  const presets = (Object.keys(RANGE_DAYS) as PresetRange[]).map((value) => ({
    value,
    label: msg(RANGE_LABEL[value]),
  }));
  return (
    <Popover>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={tip}>
              <CalendarBlank className="size-[1.05rem] text-primary" aria-hidden="true" />
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>{tip}</TooltipContent>
      </Tooltip>
      <PopoverContent align="start" className="flex w-80 flex-col gap-3 p-3">
        <Segmented
          options={presets}
          value={range === "custom" ? null : range}
          onChange={onPreset}
          size="sm"
          className="w-full"
          label={msg("usage.range.label")}
        />
        <div className="grid grid-cols-2 gap-2">
          <AppDatePicker
            value={from}
            onChange={(next) => onCustom(next, to)}
            max={to ?? todayIso}
            ariaLabel={msg("usage.range.from")}
            placeholder={msg("usage.range.from")}
          />
          <AppDatePicker
            value={to}
            onChange={(next) => onCustom(from, next)}
            min={from}
            max={todayIso}
            ariaLabel={msg("usage.range.to")}
            placeholder={msg("usage.range.to")}
          />
        </div>
      </PopoverContent>
    </Popover>
  );
}
