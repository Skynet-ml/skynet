"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { CaretDown, Clock } from "@/shared/ui/icons";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { selectTriggerClass } from "@/shared/ui/primitives/select";
import { clockColumns, formatClock, joinClock, splitClock } from "../lib/continuous-schedule";

/** One scrolling column of choices; it centers the chosen one when it opens. */
function Column({
  label,
  options,
  selected,
  onPick,
}: {
  label: string;
  options: ReadonlyArray<{ value: number; label: string }>;
  selected: number;
  onPick: (value: number) => void;
}) {
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = list.current;
    const chosen = box?.querySelector<HTMLElement>("[aria-pressed=true]");
    if (box && chosen) box.scrollTop = chosen.offsetTop - box.clientHeight / 2 + chosen.offsetHeight / 2;
    // Only on open: a pick must not move the list under the pointer.
  }, []);
  return (
    <div
      ref={list}
      role="group"
      aria-label={label}
      className="flex max-h-56 w-14 flex-col gap-0.5 overflow-y-auto overscroll-contain px-1 py-1 [scrollbar-width:none]"
    >
      {options.map((option) => {
        const on = option.value === selected;
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={on}
            onClick={() => onPick(option.value)}
            className={cn(
              "h-8 shrink-0 rounded-lg text-sm tabular-nums transition-[background-color,color,transform] duration-150 active:scale-95",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45 motion-reduce:transition-none",
              on
                ? "bg-primary-fill font-semibold text-primary-foreground shadow-sm"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

/**
 * A time field that opens hour and minute columns, plus AM and PM where the
 * locale reads a 12-hour clock. The value stays "HH:MM" on a 24-hour clock.
 */
export function TimePicker({
  id,
  value,
  onChange,
  className,
}: {
  id?: string;
  value: string;
  onChange: (time: string) => void;
  className?: string;
}) {
  const locale = getActiveIntlLocale();
  const [open, setOpen] = useState(false);
  const columns = useMemo(() => clockColumns(value, locale), [value, locale]);
  const parts = splitClock(value, columns.twelveHour);
  const pick = (patch: Partial<typeof parts>) => onChange(joinClock({ ...parts, ...patch }, columns.twelveHour));

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          id={id}
          type="button"
          data-state={open ? "open" : "closed"}
          className={cn(selectTriggerClass, "h-9 tabular-nums", className)}
        >
          <Clock aria-hidden />
          <bdi>{formatClock(value, locale)}</bdi>
          <CaretDown
            aria-hidden
            className="ms-auto size-4 opacity-50 transition-[transform,opacity] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] group-hover/select-trigger:opacity-80 group-data-[state=open]/select-trigger:rotate-180 group-data-[state=open]/select-trigger:opacity-80 motion-reduce:transition-none"
          />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-auto p-1.5">
        {/* Hours stay before minutes in every language. Each column is only as tall as its choices. */}
        <div dir="ltr" className="flex items-start divide-x divide-border/60">
          <Column label={columns.labels.hour} options={columns.hours} selected={parts.hour} onPick={(hour) => pick({ hour })} />
          <Column
            label={columns.labels.minute}
            options={columns.minutes}
            selected={parts.minute}
            onPick={(minute) => pick({ minute })}
          />
          {columns.periods && (
            <Column
              label={columns.labels.period}
              options={columns.periods}
              selected={parts.pm ? 1 : 0}
              onPick={(period) => pick({ pm: period === 1 })}
            />
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
