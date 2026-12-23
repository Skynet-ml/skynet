"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";

import { CONTEXT_DOTS, levelColor, litDots, type ContextLevel } from "./context-usage";

// A 4×4 dot matrix in a 16 px box. It fills row by row from the top start.
// RTL keeps the LTR order: it is a gauge, not reading order.
const CELLS = Array.from({ length: CONTEXT_DOTS }, (_, i) => ({
  x: (i % 4) * 4 + 2,
  y: Math.floor(i / 4) * 4 + 2,
}));

/**
 * A small dot matrix in the composer that shows how full the chat's context
 * window is. It is a button: the caller opens the context popover from it.
 * It only draws; the caller works out the numbers, so the look can change
 * without the logic. With an unknown window (`percent` null) no dot lights.
 */
export function ContextMeter({
  percent,
  level,
  className,
  ...props
}: {
  percent: number | null;
  level: ContextLevel;
} & React.ComponentProps<"button">) {
  const lit = percent == null ? 0 : litDots(percent);
  const color = levelColor(level);
  return (
    <button
      type="button"
      {...props}
      className={cn(
        "inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-[8px] text-muted-foreground outline-none transition-colors duration-150 ease-out hover:bg-muted motion-reduce:transition-none focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-muted",
        className,
      )}
    >
      <svg viewBox="0 0 16 16" className="size-4" aria-hidden>
        {CELLS.map(({ x, y }, i) => {
          const on = i < lit;
          return (
            <circle
              key={i}
              cx={x}
              cy={y}
              r={1.4}
              fill={on ? color : "currentColor"}
              opacity={on ? 1 : 0.2}
              className="transition-opacity duration-150 ease-out motion-reduce:transition-none"
            />
          );
        })}
      </svg>
    </button>
  );
}
