"use client";

import { useEffect, useState } from "react";

import { COLOR_FADE, VariantGroup } from "@/shared/ui/animated-wordmark";
import { LETTERS, TOTAL_WIDTH, VARIANT_NAMES } from "@/shared/ui/wordmark-alphabet";

const BEAT_MS = 145;
/** Each letter changes at every third beat, two letters at a time. */
const BEATS_PER_CHANGE = 3;
// Every other shape is a full letter that anyone can read; the pixels come once in four changes.
const SHAPES = ["glyph", "sans", "default", "serif"] as const;

/**
 * The look of a letter at a beat. The pixels start two beats later on each next letter, so
 * they walk through the name from left to right and never cover more than two letters.
 */
function lookAt(letter: number, beat: number) {
  const change = Math.floor((beat - 2 * letter) / BEATS_PER_CHANGE);
  // The first change of a letter starts it; until then it is solid.
  if (beat <= (2 * letter) % BEATS_PER_CHANGE) return { shape: "default", accent: false } as const;
  return {
    shape: SHAPES[((change % SHAPES.length) + SHAPES.length) % SHAPES.length]!,
    accent: (change + letter) % 2 !== 0,
  };
}

/**
 * The app's name on the splash. Its letters change on an even beat for `morphMs`, the same way
 * at each start, and then all settle into the solid wordmark. It is drawn exactly like the
 * fluid `AnimatedWordmark`, which takes its place in the setup. Reduced motion shows it solid.
 */
export function SplashWordmark({ morphMs }: { morphMs: number }) {
  // Null is the solid name.
  const [beat, setBeat] = useState<number | null>(null);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const start = performance.now();
    // A late tick does not move the beats after it: each one is read from the clock.
    const interval = setInterval(
      () => setBeat(Math.floor((performance.now() - start) / BEAT_MS)),
      BEAT_MS / 4,
    );
    const settle = setTimeout(() => {
      clearInterval(interval);
      setBeat(null);
    }, morphMs);
    return () => {
      clearInterval(interval);
      clearTimeout(settle);
    };
  }, [morphMs]);

  return (
    <span dir="ltr" className="flex w-full items-center justify-center select-none">
      <svg
        className="pointer-events-none overflow-visible"
        viewBox={`0 0 ${TOTAL_WIDTH} 92`}
        fill="currentColor"
        style={{ width: "100%", height: "auto", color: "var(--foreground)" }}
      >
        {LETTERS.map((letter, i) => {
          const { shape, accent } =
            beat === null ? { shape: "default", accent: false } : lookAt(i, beat);
          return (
            <g
              key={i}
              transform={`translate(${letter.offset}, 0)`}
              style={{ color: accent ? "var(--primary)" : undefined, transition: COLOR_FADE }}
            >
              {VARIANT_NAMES.map((name) => (
                <VariantGroup key={name} variant={name} letter={letter} active={shape === name} />
              ))}
            </g>
          );
        })}
      </svg>
    </span>
  );
}
