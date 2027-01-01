"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import { formatDuration, formatTimeLeft } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Spinner } from "@/shared/ui/spinner";
import { TaskProgress } from "@/shared/ui/task-progress";

interface WaitProgressProps {
  /** From `useWait`; null draws nothing. */
  wait: Wait | null;
  /** What the user waits for, such as "Reading token usage". */
  label: string;
  /**
   * Take the place of the skeleton or the old content beside it: the startup screen's ring
   * over the line, in the middle of the parent. The other children of the parent do not show
   * (`data-slow-load` in globals.css), so a slow load is one layer. The parent needs `relative`.
   */
  floating?: boolean;
  className?: string;
}

/** A wait's share and time as text, for a place that has no room for `WaitProgress`. */
export function waitText({ fraction, secondsLeft, late, elapsedMs }: Wait) {
  const locale = getActiveIntlLocale();
  return {
    // Round down, as the bar does: 100% only when the work is done.
    percent:
      fraction === null
        ? null
        : new Intl.NumberFormat(locale, { style: "percent" }).format(
            Math.floor(fraction * 100) / 100,
          ),
    time: late
      ? msg("shared.wait.late")
      : secondsLeft === null
        ? formatDuration(elapsedMs / 1000)
        : formatMsg("shared.wait.time_left", { time: formatTimeLeft(secondsLeft, locale) }),
  };
}

/** A long wait's progress and time left: one line, or a loader in place of the content. */
export function WaitProgress({ wait, label, floating = false, className }: WaitProgressProps) {
  if (!wait) return null;
  const { percent, time } = waitText(wait);
  const line = (
    <div
      className={cn(
        "flex w-full max-w-sm flex-col gap-2 text-start",
        !floating && "animate-in fade-in duration-200 motion-reduce:animate-none",
        className,
      )}
    >
      <div className="flex items-baseline justify-between gap-3 text-xs">
        <span className="min-w-0 truncate font-medium text-foreground">{label}</span>
        <span className="shrink-0 tabular-nums text-muted-foreground">{time}</span>
      </div>
      <TaskProgress
        aria-label={label}
        value={wait.fraction === null ? null : Math.floor(wait.fraction * 100)}
        max={wait.fraction === null ? null : 100}
        count={percent ?? undefined}
      />
    </div>
  );
  if (!floating) return line;
  return (
    <div data-slow-load className="@container flex h-full w-full min-w-44 flex-1 flex-col">
      {/* The ring and the space around it grow with the place: a menu, a panel, a page. */}
      <div className="flex min-h-36 grow flex-col items-center justify-center gap-5 px-4 py-6 animate-in fade-in zoom-in-95 duration-300 ease-out motion-reduce:animate-none @md:min-h-64 @md:gap-6 @3xl:min-h-[min(28rem,60dvh)] @3xl:gap-8">
        <Spinner now size="boot" className="size-8 text-primary @md:size-10 @3xl:size-14" />
        {line}
      </div>
    </div>
  );
}
