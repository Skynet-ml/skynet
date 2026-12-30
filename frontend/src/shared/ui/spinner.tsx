"use client";

import type { ReactNode } from "react";

import { useSpinnerForecast } from "@/shared/hooks/use-spinner-forecast";
import { cn } from "@/shared/lib/utils";

// The app's one loading spinner, the same plain ring as the desktop startup
// screen: a faint track and a half arc that turns. It is an SVG, so a size-*
// class sizes it like an icon (a button's icon size applies too), and the line
// scales with the size. Colour comes from currentColor.
// A forecast decides at the start of a wait: with less than 3 seconds to see, no
// ring shows and `idle` stays (the loading rules in frontend/AGENTS.md).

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

interface RingProps {
  /** A preset size. Without it, a size-* class or the parent's icon size sets it (16px otherwise). */
  size?: SpinnerSize;
  /** Colour comes from the text colour. */
  className?: string;
}

export type SpinnerProps = RingProps &
  (
    | {
        /** A mark for running work, or a wait that is already known to be slow: no forecast. */
        now: true;
        name?: undefined;
        idle?: undefined;
      }
    | {
        now?: false;
        /** What the user waits for, such as "wallet-top-up". Its past times give the forecast. */
        name: string;
        /** What a short wait shows: the icon or text that the ring replaces, or a bone. */
        idle: ReactNode;
      }
  );

/**
 * The text of a button that works. A short wait keeps the text; a wait worth a ring shows the
 * ring at once in its place, at the same width. `name` is the wait's name, as in `Spinner`.
 */
export function BusyLabel({
  busy,
  name,
  children,
}: {
  busy: boolean;
  name: string;
  children: ReactNode;
}) {
  return busy ? <WorkingLabel name={name}>{children}</WorkingLabel> : children;
}

function WorkingLabel({ name, children }: { name: string; children: ReactNode }) {
  const worth = useSpinnerForecast(name);
  if (!worth) return children;
  return (
    <span className="relative inline-flex items-center justify-center">
      {/* Clear, not removed: the button keeps its name for screen readers. */}
      <span className="opacity-0">{children}</span>
      <span className="absolute">
        <Ring className="block size-3.5" />
      </span>
    </span>
  );
}

/** Decorative spinner; the caller owns the accessible busy state. */
export function Spinner({ size, className, ...wait }: SpinnerProps) {
  if (wait.now) return <Ring size={size} className={className} />;
  return (
    <ForecastRing name={wait.name} idle={wait.idle} size={size} className={className} />
  );
}

function ForecastRing({ name, idle, ...ring }: RingProps & { name: string; idle: ReactNode }) {
  return useSpinnerForecast(name) ? <Ring {...ring} /> : idle;
}

function Ring({ size, className }: RingProps) {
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
