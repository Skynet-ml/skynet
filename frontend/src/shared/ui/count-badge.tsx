import { Children, useState, type ComponentProps } from "react";
import { cn } from "@/shared/lib/utils";

/** A count that gives one small pulse when its value changes, never when it first shows. */
export function PulseOnChange({ className, children, ...props }: ComponentProps<"span">) {
  const value = Children.toArray(children).join("");
  const [seen, setSeen] = useState({ value, changes: 0 });
  if (seen.value !== value) setSeen({ value, changes: seen.changes + 1 });
  return (
    // A new key restarts the animation when a second change comes during the first.
    <span
      key={seen.changes}
      className={cn("inline-block", seen.changes > 0 && "count-pulse", className)}
      {...props}
    >
      {children}
    </span>
  );
}

/** Numeric badge on an icon/button corner (`overlay`) or inline beside it. */
export function CountBadge({
  overlay = false,
  tone = "primary",
  className,
  ...props
}: ComponentProps<"span"> & { overlay?: boolean; tone?: "primary" | "danger" }) {
  return (
    <PulseOnChange
      className={cn(
        "grid min-w-4 place-items-center rounded-full px-1 text-[0.5625rem] font-bold leading-4 tabular-nums",
        tone === "danger"
          ? "bg-destructive text-white dark:text-primary-foreground"
          : "bg-primary-fill text-primary-foreground",
        overlay && "absolute -end-0.5 -top-0.5",
        className,
      )}
      {...props}
    />
  );
}

/** Quiet count next to a label, tab or section title. `active` tints it with the brand color. */
export function CountPill({
  active = false,
  className,
  ...props
}: ComponentProps<"span"> & { active?: boolean }) {
  return (
    <PulseOnChange
      className={cn(
        "inline-flex items-center rounded-md px-1.5 py-px text-[0.6875rem] font-medium tabular-nums",
        active ? "bg-primary-fill text-primary-foreground" : "bg-foreground/10 text-foreground/75",
        className,
      )}
      {...props}
    />
  );
}
