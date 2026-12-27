"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";

import { cn } from "@/shared/lib/utils";
import { Check, CHECK_PATH, CHECK_STROKE, type IconProps } from "@/shared/ui/icons";

const EASE_SNAPPY = [0.2, 0.8, 0.2, 1] as const;

/** How a mark leaves in a swap; the entering one plays it backwards. Matches --duration-fast. */
export const SWAP_OUT = { opacity: 0, scale: 0.5, filter: "blur(2px)" } as const;
export const SWAP_TRANSITION = { duration: 0.12, ease: EASE_SNAPPY } as const;

/**
 * The app-standard icon change (copy to check, play to pause): both icons share one cell, and one
 * blur and crossfade takes the old one to the new one. It never plays on the first render.
 */
export function IconSwap({
  id,
  className,
  children,
}: {
  /** Names the icon on show; a new id plays the swap. */
  id: string;
  className?: string;
  children: React.ReactNode;
}) {
  const reduce = useReducedMotion();
  return (
    <span className={cn("inline-grid shrink-0 place-items-center", className)}>
      <AnimatePresence initial={false}>
        <motion.span
          key={id}
          initial={reduce ? false : SWAP_OUT}
          animate={{ opacity: 1, scale: 1, filter: "blur(0px)" }}
          exit={reduce ? undefined : SWAP_OUT}
          transition={SWAP_TRANSITION}
          className="col-start-1 row-start-1 inline-flex"
        >
          {children}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

/**
 * The success check, drawn as one stroke when it mounts. Inside an {@link IconSwap} it draws only
 * when the state turns to done, so a check that was already there on load stays still.
 */
export function DrawnCheck({ className }: Pick<IconProps, "className">) {
  const reduce = useReducedMotion();
  if (reduce) return <Check className={className} aria-hidden="true" />;
  return (
    <svg
      viewBox="0 0 24 24"
      width="1em"
      height="1em"
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      <motion.path
        d={CHECK_PATH}
        strokeWidth={CHECK_STROKE}
        initial={{ pathLength: 0 }}
        animate={{ pathLength: 1 }}
        transition={{ duration: 0.2, ease: EASE_SNAPPY }}
      />
    </svg>
  );
}
