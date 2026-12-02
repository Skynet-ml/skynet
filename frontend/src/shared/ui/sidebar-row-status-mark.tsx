import { cn } from "@/shared/lib/utils";

import type { SidebarRowStatus } from "./sidebar-row-status";

interface SidebarRowStatusMarkProps {
  /** The state to show. Null shows the plain dot in `color`. */
  status: SidebarRowStatus;
  /** What a screen reader hears for the mark. */
  label: string;
  /** The color of the working arc and of the plain dot; a theme token. */
  color?: string;
}

/**
 * The live mark in the trailing slot of a sidebar row, for optimization rows and chat rows.
 * Working is an arc that spins (a static arc with reduced motion). Unread is a filled blue
 * dot. A question is an amber ring around a dot, so it differs from unread in shape and color.
 * Every mark is static except the working arc: nothing pulses.
 *
 * Args:
 *   status: The state to show.
 *   label: The accessible name of the mark.
 *   color: The color of the working arc and of the plain dot.
 */
export function SidebarRowStatusMark({
  status,
  label,
  color = "var(--status-running)",
}: SidebarRowStatusMarkProps) {
  const base = "inline-flex size-2.5 shrink-0 items-center justify-center rounded-full";
  if (status === "working") {
    return (
      <span
        role="img"
        aria-label={label}
        className={cn(
          base,
          "animate-spin border-[1.5px] border-current border-t-transparent motion-reduce:animate-none",
        )}
        style={{ color }}
      />
    );
  }
  if (status === "question") {
    return (
      <span
        role="img"
        aria-label={label}
        className={cn(base, "border-[1.5px] border-[var(--warning)]")}
      >
        <span className="size-1 rounded-full bg-[var(--warning)]" />
      </span>
    );
  }
  return (
    <span role="img" aria-label={label} className={base}>
      {status === "unread" ? (
        <span className="size-2 rounded-full bg-info" />
      ) : (
        <span className="size-2 rounded-full" style={{ backgroundColor: color }} />
      )}
    </span>
  );
}
