"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { APP_NAME } from "@/shared/lib/brand";
import { HoatzinShapes } from "@/shared/ui/app-mark";
import {
  LETTERS,
  type LetterDef,
  TOTAL_WIDTH,
  VARIANT_NAMES,
} from "./wordmark-alphabet";

// The hoatzin brand mark (shared/ui/app-mark.tsx) leads the letters, taller than them:
// the cropped neck ends on the baseline (y=90) and the crest rises above the cap height.
// It stays still while the letters morph.
const MARK_TOP = -30;
const MARK_HEIGHT = 120;
const MARK_WIDTH = 111;
const MARK_GAP = 22;
const MARK_SHIFT = MARK_WIDTH + MARK_GAP;
export type VariantName = (typeof VARIANT_NAMES)[number];

export function pickRandom(total: number, count: number): number[] {
  const indices: number[] = [];
  const pool = Array.from({ length: total }, (_, i) => i);
  for (let i = 0; i < Math.min(count, total); i++) {
    const r = Math.floor(Math.random() * pool.length);
    indices.push(pool[r]!);
    pool.splice(r, 1);
  }
  return indices;
}

export function randomOtherVariant(current: VariantName): VariantName {
  const others = VARIANT_NAMES.filter((v) => v !== current);
  return others[Math.floor(Math.random() * others.length)]!;
}

const FADE = "300ms cubic-bezier(0.215, 0.610, 0.355, 1.000)";
// Only the outgoing variant fades. When both sides of a swap faded, ticks faster
// than the fade (120-250 ms) left letters fully blank for hundreds of ms.
const FADE_OUT = `opacity ${FADE}`;
/** A letter changes colour at the same speed as its shape. */
export const COLOR_FADE = `color ${FADE}`;

/** Return `prev` with the letters at `indices` flipped between the rest and the accent colour. */
export function flipAt(prev: boolean[], indices: number[]): boolean[] {
  const next = [...prev];
  for (const i of indices) next[i] = !next[i];
  return next;
}

export function VariantGroup({
  variant,
  letter,
  active,
}: {
  variant: VariantName;
  letter: LetterDef;
  active: boolean;
}) {
  const content = letter.variants;
  const style = active ? { opacity: 1, transition: "none" } : { opacity: 0, transition: FADE_OUT };

  if (variant === "glyph") {
    return (
      <g style={style}>
        {content.glyph.map((r, i) => (
          <rect key={i} x={r.x} y={r.y} width={r.w} height={r.h} />
        ))}
      </g>
    );
  }

  const d =
    variant === "default" ? content.default : variant === "serif" ? content.serif : content.sans;

  return <path d={d} style={style} />;
}

/**
 * Animated app wordmark with morphing SVG letters, spelling the app's name.
 *
 * Each letter is a <g> with 4 variant sub-groups (default, glyph, serif, sans).
 * On hover a rapid interval (250ms) randomly picks 2-3 letters each tick and
 * switches each to a random variant via opacity. The same letters flip between
 * the text colour and the theme accent in the same tick. On mouse leave everything
 * resets to the default variant and colour.
 */
export function AnimatedWordmark({
  size = 28,
  className,
  autoMorph = false,
  autoMorphDuration,
  morphSpeed = 250,
  fluid = false,
  withMark = false,
}: {
  size?: number;
  className?: string;
  /** Morph continuously from mount, independent of hover (for splash/idle states) */
  autoMorph?: boolean;
  /** When set (ms), an auto-morphing wordmark settles back to its default
   *  variant after this many ms instead of morphing forever — for persistent
   *  surfaces (navbar, landing) where perpetual motion gets distracting.
   *  Ignored unless `autoMorph` is on. */
  autoMorphDuration?: number;
  /** Interval in ms between morph ticks (default 250) */
  morphSpeed?: number;
  /** Fill the parent's width (height derives from the viewBox) instead of using `size`. */
  fluid?: boolean;
  /** Lead with the hoatzin brand mark, drawn at the letters' height. */
  withMark?: boolean;
}) {
  const totalWidth = withMark ? TOTAL_WIDTH + MARK_SHIFT : TOTAL_WIDTH;
  const [activeVariants, setActiveVariants] = useState<VariantName[]>(() =>
    LETTERS.map(() => "default"),
  );
  // True marks a letter that shows the other colour of the theme for now.
  const [flipped, setFlipped] = useState<boolean[]>(() => LETTERS.map(() => false));
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const stopTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reducedMotionRef = useRef(false);
  // True while autoMorph owns the animation; a timed autoMorph hands control
  // back to hover once it settles.
  const autoActiveRef = useRef(false);

  useEffect(() => {
    const mql = window.matchMedia("(prefers-reduced-motion: reduce)");
    reducedMotionRef.current = mql.matches;
    const handler = (e: MediaQueryListEvent) => {
      reducedMotionRef.current = e.matches;
    };
    mql.addEventListener("change", handler);
    return () => mql.removeEventListener("change", handler);
  }, []);

  const startMorph = useCallback(() => {
    if (intervalRef.current) return;

    intervalRef.current = setInterval(() => {
      const count = 2 + Math.floor(Math.random() * 2); // Picks 2 or 3 letters to change
      const indices = pickRandom(LETTERS.length, count);

      setActiveVariants((prev) => {
        const next = [...prev];
        for (const idx of indices) {
          next[idx] = randomOtherVariant(prev[idx] ?? "default");
        }
        return next;
      });
      setFlipped((prev) => flipAt(prev, indices));
    }, morphSpeed);
  }, [morphSpeed]);

  const stopMorph = useCallback(() => {
    if (intervalRef.current != null) {
      clearInterval(intervalRef.current);
      intervalRef.current = null;
    }
    setActiveVariants(LETTERS.map(() => "default"));
    setFlipped(LETTERS.map(() => false));
  }, []);

  const handleMouseEnter = useCallback(() => {
    // While autoMorph owns the lifecycle the wordmark is already morphing — hover
    // must not spin up a second interval.
    if (autoActiveRef.current) return;
    if (!reducedMotionRef.current) startMorph();
  }, [startMorph]);

  const handleMouseLeave = useCallback(() => {
    // Never reset a continuously-morphing wordmark on leave; it should keep
    // morphing regardless of hover.
    if (autoActiveRef.current) return;
    stopMorph();
  }, [stopMorph]);

  useEffect(() => {
    if (autoMorph && !reducedMotionRef.current) {
      // Clear any stale ref before starting to avoid the guard in startMorph
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
        intervalRef.current = null;
      }
      autoActiveRef.current = true;
      startMorph();
      if (autoMorphDuration != null) {
        stopTimeoutRef.current = setTimeout(() => {
          autoActiveRef.current = false;
          stopMorph();
        }, autoMorphDuration);
      }
    }
    return () => {
      autoActiveRef.current = false;
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
        intervalRef.current = null;
      }
      if (stopTimeoutRef.current) {
        clearTimeout(stopTimeoutRef.current);
        stopTimeoutRef.current = null;
      }
    };
  }, [autoMorph, autoMorphDuration, startMorph, stopMorph]);

  // `size` stays the letters' height; with the mark the box grows upward to hold the crest.
  const top = withMark ? MARK_TOP : 0;
  const boxHeight = 92 - top;
  const svgHeight = (size * boxHeight) / 92;
  const svgWidth = (svgHeight * totalWidth) / boxHeight;

  return (
    <span
      dir="ltr"
      className={`${fluid ? "flex w-full justify-center" : "inline-flex"} items-center text-primary select-none cursor-default ${className ?? ""}`}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      role="img"
      aria-label={APP_NAME}
    >
      <svg
        className="overflow-visible transition-all duration-300 pointer-events-none"
        width={fluid ? undefined : svgWidth}
        height={fluid ? undefined : svgHeight}
        viewBox={`0 ${top} ${totalWidth} ${boxHeight}`}
        fill="currentColor"
        stroke="none"
        xmlns="http://www.w3.org/2000/svg"
        style={fluid ? { width: "100%", height: "auto", color: "var(--foreground)" } : { color: "var(--foreground)" }}
      >
        {withMark && (
          // Fluid lockups fill a wide column and need the larger artwork; fixed ones are header-sized.
          <HoatzinShapes
            detail={fluid || svgHeight >= 64 ? "full" : "simple"}
            y={MARK_TOP}
            width={MARK_WIDTH}
            height={MARK_HEIGHT}
          />
        )}
        {LETTERS.map((letter, li) => (
          <g
            key={li}
            transform={`translate(${letter.offset + (withMark ? MARK_SHIFT : 0)}, 0)`}
            style={{ color: flipped[li] ? "var(--primary)" : undefined, transition: COLOR_FADE }}
          >
            {VARIANT_NAMES.map((name) => (
              <VariantGroup
                key={name}
                variant={name}
                letter={letter}
                active={activeVariants[li] === name}
              />
            ))}
          </g>
        ))}
      </svg>
    </span>
  );
}
