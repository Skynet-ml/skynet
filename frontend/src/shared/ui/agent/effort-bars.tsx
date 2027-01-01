import { cn } from "@/shared/lib/utils";

/**
 * The effort of the chosen model as rising bars. It is only a picture, so the name of the level
 * must stay in the accessible name of the control around it.
 */
export function EffortBars({
  levels,
  level,
  className,
}: {
  /** The levels of the model, weakest first. */
  levels: readonly string[];
  level: string;
  className?: string;
}) {
  const at = levels.indexOf(level);
  if (at < 0) return null;
  return (
    <span className={cn("inline-flex h-3 items-end gap-px", className)} aria-hidden="true">
      {levels.map((each, i) => (
        <span
          key={each}
          className={cn("w-0.5", i <= at ? "bg-current" : "bg-current/25")}
          style={{ height: `${Math.round(((i + 1) / levels.length) * 100)}%` }}
        />
      ))}
    </span>
  );
}
