"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { NumberInput } from "@/shared/ui/number-input";
import { Segmented } from "@/shared/ui/segmented";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import type { ScheduleRule } from "@/shared/types/continuous";
import { cn } from "@/shared/lib/utils";
import {
  FREQUENCIES,
  MAX_EVERY,
  PRESETS,
  applyPreset,
  presetOf,
  scheduleProblem,
  scheduleSummary,
  timeZoneOptions,
  withTime,
  type RepeatFrequency,
  type SchedulePreset,
} from "@/shared/lib/schedule-rule";
import { ScheduleCalendar } from "./schedule-calendar";
import { TimePicker } from "./time-picker";

const PRESET_KEYS: Record<SchedulePreset, MessageKey> = {
  hourly: "continuous_tab.schedule.preset.hourly",
  daily: "continuous_tab.schedule.preset.daily",
  weekdays: "continuous_tab.schedule.preset.weekdays",
  weekly: "continuous_tab.schedule.preset.weekly",
  monthly: "continuous_tab.schedule.preset.monthly",
  once: "chat_schedule.once",
  custom: "continuous_tab.schedule.preset.custom",
};

const UNIT_KEYS: Record<RepeatFrequency, MessageKey> = {
  hourly: "continuous_tab.schedule.unit.hourly",
  daily: "continuous_tab.schedule.unit.daily",
  weekly: "continuous_tab.schedule.unit.weekly",
  monthly: "continuous_tab.schedule.unit.monthly",
};

/** What a kind of schedule calls its own things; every other word of the editor is the same for all. */
export interface ScheduleWords {
  /** The name of the setting. */
  label: string;
  /** A day without a run. */
  none: string;
  /** The number of runs on a day. */
  count: (count: number) => string;
}

/** The rule in words, with its time zone. */
export function describeSchedule(rule: ScheduleRule): string {
  const { key, params } = scheduleSummary(rule, getActiveIntlLocale());
  return formatMsg("continuous_tab.schedule.in_zone", {
    schedule: formatMsg(key, params),
    timezone: rule.timezone.replaceAll("_", " "),
  });
}

/** A moment in the viewer's own zone, such as "Dec 24, 2026, 9:00 AM"; a dash for none. */
export function formatWhen(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(getActiveIntlLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

/** The presets as segments when every name fits in full, else as a dropdown. */
function PresetChooser({
  value,
  onPick,
  label,
  presets,
  placeholder,
  compact,
}: {
  value: SchedulePreset | null;
  onPick: (preset: SchedulePreset) => void;
  label: string;
  presets: readonly SchedulePreset[];
  placeholder?: string;
  compact: boolean;
}) {
  const probe = useRef<HTMLSpanElement>(null);
  const [fits, setFits] = useState(false);
  const focused = useRef(false);
  const closing = useRef(false);
  const names = presets.map((preset) => msg(PRESET_KEYS[preset]));
  const text = names.join("|");
  // The names differ by a factor of two between languages, so no fixed screen width tells
  // whether they fit. The probe has the segments' own type and spacing and is never cut.
  useLayoutEffect(() => {
    const needed = probe.current;
    const room = needed?.parentElement;
    if (compact || !needed || !room) return;
    const measure = () => {
      // An open dropdown has its focus in a list outside this room. A window resize closes
      // that list first, and the focus is on the page until the list gives it back.
      focused.current =
        room.contains(document.activeElement) ||
        !!room.querySelector("[aria-expanded=true]") ||
        (closing.current && document.activeElement === document.body);
      setFits(needed.offsetWidth <= room.clientWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(room);
    observer.observe(needed);
    return () => observer.disconnect();
  }, [compact, text]);
  // The other control replaces the one with the focus, so the focus moves with it.
  useLayoutEffect(() => {
    if (!focused.current) return;
    probe.current?.parentElement
      ?.querySelector<HTMLElement>("[role=combobox], [role=radio][tabindex='0']")
      ?.focus();
  }, [fits]);

  return (
    <div className="relative w-full">
      {!compact && (
        <span
          ref={probe}
          aria-hidden
          data-preset-probe
          className="pointer-events-none invisible absolute start-0 top-0 inline-grid w-max auto-cols-fr grid-flow-col gap-0.5 p-0.5"
        >
          {names.map((name) => (
            <span key={name} className="whitespace-nowrap px-1 text-xs font-medium">
              {name}
            </span>
          ))}
        </span>
      )}
      {fits && !compact ? (
        <Segmented
          value={value}
          onChange={onPick}
          label={label}
          size="sm"
          className="w-full"
          segmentClassName="px-1"
          options={presets.map((preset, i) => ({ value: preset, label: names[i]! }))}
        />
      ) : (
        <Select
          value={value ?? ""}
          onValueChange={(next) => onPick(next as SchedulePreset)}
          onOpenChange={(open) => {
            closing.current = !open;
          }}
        >
          <SelectTrigger className="w-full" aria-label={label}>
            <SelectValue placeholder={placeholder} />
          </SelectTrigger>
          <SelectContent
            onCloseAutoFocus={() => {
              closing.current = false;
            }}
          >
            {presets.map((preset, i) => (
              <SelectItem key={preset} value={preset}>
                {names[i]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </div>
  );
}

/**
 * When a schedule runs, edited in one calendar card: the schedule in
 * words, one-click presets, a month calendar where the days are
 * picked by clicking dates, and the time and time zone along its foot.
 */
export function ScheduleEditor({
  value,
  onChange,
  idPrefix,
  words,
  presets = PRESETS,
  compact = false,
  keeps,
}: {
  value: ScheduleRule;
  onChange: (rule: ScheduleRule) => void;
  idPrefix: string;
  words: ScheduleWords;
  /** The choices that fit this schedule; a single one shows no chooser. */
  presets?: readonly SchedulePreset[];
  /** For a place that is narrow on a wide screen too, such as a chat. */
  compact?: boolean;
  /**
   * The present times in words, when no rule can show them (every 10 minutes). The editor
   * then shows these words, and `value` only becomes the rule once a repeat is picked.
   */
  keeps?: string;
}) {
  const locale = getActiveIntlLocale();
  const preset = presetOf(value, locale);
  const problem = scheduleProblem(value);
  const zones = useMemo(() => timeZoneOptions(value.timezone), [value.timezone]);
  const [customPicked, setCustomPicked] = useState(false);

  const set = (patch: Partial<ScheduleRule>) => onChange({ ...value, ...patch });
  const pickPreset = (next: SchedulePreset) => {
    setCustomPicked(next === "custom");
    // A one-time rule has no unit to repeat by, so "Custom" starts from every day.
    if (next !== "custom") onChange(applyPreset(value, next, locale));
    else if (value.frequency === "once") onChange(applyPreset(value, "daily", locale));
    else if (keeps) onChange({ ...value });
  };
  const hourly = value.frequency === "hourly";
  // "Custom" keeps the rule as it is, so the choice is held here until the rule itself differs.
  const showCustom = customPicked || preset === "custom";
  const field = "space-y-1.5";

  return (
    <div className="w-full max-w-xl overflow-hidden rounded-2xl border border-border/60 bg-card shadow-sm">
      <div className="space-y-4 p-4 sm:p-5">
        <p className="text-base font-semibold leading-snug" aria-live="polite">
          {keeps ? (
            keeps
          ) : problem ? (
            <span className="text-[var(--warning)]">{msg(problem)}</span>
          ) : (
            describeSchedule(value)
          )}
        </p>
        {presets.length > 1 && (
          <PresetChooser
            value={keeps ? null : showCustom ? "custom" : preset}
            onPick={pickPreset}
            label={words.label}
            presets={presets}
            placeholder={keeps}
            compact={compact}
          />
        )}
        {!keeps && <ScheduleCalendar value={value} onChange={onChange} words={words} />}
      </div>

      {!keeps && (
        <div className="flex flex-wrap items-end gap-x-3 gap-y-3 border-t border-border/60 bg-muted/40 px-4 py-3 sm:px-5">
          {showCustom && (
            <div className={field}>
              <Label htmlFor={`${idPrefix}-every`} className="text-xs text-muted-foreground">
                {msg("continuous_tab.schedule.every")}
              </Label>
              <div className="flex gap-2">
                <NumberInput
                  id={`${idPrefix}-every`}
                  value={value.every}
                  min={1}
                  max={MAX_EVERY[value.frequency]}
                  onChange={(every) => set({ every })}
                  className="w-24"
                />
                <Select
                  value={value.frequency}
                  onValueChange={(frequency) => {
                    const next = frequency as RepeatFrequency;
                    set({
                      frequency: next,
                      every: Math.min(value.every, MAX_EVERY[next]),
                      weekdays:
                        next === "weekly" && value.weekdays.length === 0 ? [0] : value.weekdays,
                    });
                  }}
                >
                  <SelectTrigger className="w-28" aria-label={msg("continuous_tab.schedule.unit")}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {FREQUENCIES.map((f) => (
                      <SelectItem key={f} value={f}>
                        {msg(UNIT_KEYS[f])}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
          )}

          <div className={field}>
            <Label htmlFor={`${idPrefix}-time`} className="text-xs text-muted-foreground">
              {msg(hourly ? "continuous_tab.schedule.start_at" : "continuous_tab.schedule.at")}
            </Label>
            <TimePicker
              id={`${idPrefix}-time`}
              value={value.time}
              onChange={(time) => onChange(withTime(value, time))}
              className="w-36 bg-background"
            />
          </div>

          <div className={cn(field, "min-w-48 flex-1")}>
            <Label htmlFor={`${idPrefix}-zone`} className="text-xs text-muted-foreground">
              {msg("continuous_tab.schedule.timezone")}
            </Label>
            <Select value={value.timezone} onValueChange={(timezone) => set({ timezone })}>
              <SelectTrigger id={`${idPrefix}-zone`} className="w-full bg-background">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {zones.map((zone) => (
                  <SelectItem key={zone} value={zone}>
                    <bdi>{zone.replaceAll("_", " ")}</bdi>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {value.frequency === "monthly" && value.month_day > 28 && (
            <p className="basis-full text-xs text-muted-foreground">
              {msg("continuous_tab.schedule.month_end")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
