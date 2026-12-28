"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import { formatDuration, formatTimeLeft } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { TaskProgress } from "@/shared/ui/task-progress";

interface WaitProgressProps {
  /** From `useWait`; null draws nothing. */
  wait: Wait | null;
  /** What the user waits for, such as "Reading token usage". */
  label: string;
  /**
   * Draw a card over a skeleton or over old content that waits for new data. It takes no
   * space, so nothing moves when it comes or goes. The parent needs `relative`.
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

/** A long wait's progress and time left, for a skeleton, a spinner or dimmed content. */
export function WaitProgress({ wait, label, floating = false, className }: WaitProgressProps) {
  if (!wait) return null;
  const { percent, time } = waitText(wait);
  const line = (
    <div
      className={cn(
        "flex w-full max-w-sm flex-col gap-2 text-start animate-in fade-in duration-200 motion-reduce:animate-none",
        floating && "rounded-xl border border-border/60 bg-popover p-3 shadow-md",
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
    <div className="pointer-events-none absolute inset-0 z-10 px-4 pt-6">
      <div className="sticky top-6 flex justify-center">{line}</div>
    </div>
  );
}
