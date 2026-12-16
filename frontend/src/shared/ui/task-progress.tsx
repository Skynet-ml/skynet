import type { ReactNode } from "react";

import { cn } from "@/shared/lib/utils";

interface TaskProgressProps {
  /** Work done, on a 0–`max` scale. Without both, the bar is striped: the total is unknown. */
  value?: number | null;
  max?: number | null;
  /** The mono figure at the line end, such as "12/40". */
  count?: ReactNode;
  label?: ReactNode;
  icon?: ReactNode;
  /** The task finished: the fill and the figure go quiet. */
  done?: boolean;
  "aria-label"?: string;
  className?: string;
}

/**
 * One tqdm-style progress line, the same as a desktop startup step: an optional icon and
 * label, a thin rounded bar, and a mono count at the end. Use it for task progress only,
 * not for quota or share meters.
 */
export function TaskProgress({
  value,
  max,
  count,
  label,
  icon,
  done = false,
  "aria-label": ariaLabel,
  className,
}: TaskProgressProps) {
  const known = value != null && max != null && max > 0;
  // Round down, like tqdm: the bar is full only when the task is.
  const pct = known ? Math.floor(Math.max(0, Math.min(1, value / max)) * 100) : 0;
  return (
    <div className={cn("flex min-w-0 items-center gap-3 text-sm", className)}>
      {icon && (
        <span className="grid size-[18px] shrink-0 place-items-center text-primary">{icon}</span>
      )}
      {label && (
        <span
          className={cn(
            "min-w-0 truncate",
            done ? "text-muted-foreground" : "font-semibold text-foreground",
          )}
        >
          {label}
        </span>
      )}
      <div
        role="progressbar"
        aria-label={ariaLabel}
        aria-valuemin={0}
        aria-valuemax={known ? max : undefined}
        aria-valuenow={known ? value : undefined}
        className={cn(
          "h-1 min-w-24 flex-1 overflow-hidden rounded-full",
          known
            ? "bg-primary/15"
            : "bg-[repeating-linear-gradient(90deg,var(--primary)_0_6px,transparent_6px_10px)] opacity-60",
        )}
      >
        {known && (
          <div
            className={cn(
              "h-full rounded-full transition-[width] duration-200 ease-[cubic-bezier(0.2,0.8,0.2,1)] motion-reduce:transition-none",
              done ? "bg-primary/55" : "bg-primary",
            )}
            style={{ width: `${pct}%` }}
          />
        )}
      </div>
      {count != null && (
        <span
          dir="ltr"
          className={cn(
            "shrink-0 whitespace-nowrap font-mono text-xs tabular-nums",
            done ? "text-muted-foreground" : "font-medium text-foreground",
          )}
        >
          {count}
        </span>
      )}
    </div>
  );
}
