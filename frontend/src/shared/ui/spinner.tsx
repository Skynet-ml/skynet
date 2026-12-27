import { cn } from "@/shared/lib/utils";

// The app's one loading spinner, the same plain ring as the desktop startup
// screen: a faint track and a half arc that turns. It is an SVG, so a size-*
// class sizes it like an icon (a button's icon size applies too), and the line
// scales with the size. Colour comes from currentColor.

type SpinnerSize = "xs" | "sm" | "md" | "lg" | "xl" | "page" | "boot";

const SIZE_CLASS: Record<SpinnerSize, string> = {
  xs: "size-3",
  sm: "size-4",
  md: "size-5",
  lg: "size-6",
  xl: "size-8",
  page: "size-[40px]",
  boot: "size-[56px]",
};

// A 24-unit box with a 3-unit line: 2px at 16px, 4px at 32px.
const LINE = 3;
// The loading-state sizes keep the startup screen's thinner line, 4px on a 56px ring.
const BOOT_LINE = (24 * 4) / 56;

export interface SpinnerProps {
  /** A preset size. Without it, a size-* class or the parent's icon size sets it (16px otherwise). */
  size?: SpinnerSize;
  /** Colour comes from the text colour. */
  className?: string;
}

/** Decorative spinner; the caller owns the accessible busy state. */
export function Spinner({ size, className }: SpinnerProps) {
  const line = size === "page" || size === "boot" ? BOOT_LINE : LINE;
  const r = 12 - line / 2;
  const half = Math.PI * r;
  return (
    <svg
      aria-hidden
      viewBox="0 0 24 24"
      width={16}
      height={16}
      fill="none"
      stroke="currentColor"
      strokeWidth={line}
      className={cn(
        "shrink-0 animate-spin [animation-duration:900ms] motion-reduce:animate-none",
        size && SIZE_CLASS[size],
        className,
      )}
    >
      <circle cx="12" cy="12" r={r} opacity={0.2} />
      <circle cx="12" cy="12" r={r} strokeDasharray={`${half} ${half * 2}`} />
    </svg>
  );
}
