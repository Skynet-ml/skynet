"use client";

import { useEffect, useState } from "react";

import {
  COLOR_FADE,
  flipAt,
  pickRandom,
  randomOtherVariant,
  VariantGroup,
  type VariantName,
} from "@/shared/ui/animated-wordmark";
import { layoutPhrase, VARIANT_NAMES } from "./wordmark-alphabet";

const MORPH_MS = 250;
const MORPH_FOR_MS = 10_000;
const MAX_GLYPHS = 2;
const TYPE_START_MS = 230;
const TYPE_LETTER_MS = 37;
const TYPE_PAUSE_MS = TYPE_LETTER_MS;
const SETTLE_MS = 200;

/** Return the delay in ms before each letter of `text` appears, and when the last one is in. */
function typeDelays(text: string, start: number): { delays: number[]; end: number } {
  const delays: number[] = [];
  let at = start;
  for (const word of text.split(/\s+/).filter(Boolean)) {
    for (let i = 0; i < word.length; i++, at += TYPE_LETTER_MS) delays.push(at);
    at += TYPE_PAUSE_MS;
  }
  return { delays, end: at - TYPE_PAUSE_MS };
}

/**
 * Draw `text` in the wordmark letters at `height` px. The letters appear one by one,
 * with a pause between words. Morph 2 or 3 letters every 250 ms, and flip the same letters
 * to the other theme colour, for the first 10 seconds, then show the default letters. With reduced motion
 * the letters stay still. Check `canMorphPhrase(text, locale)` before you use it.
 *
 * Args:
 *   text: The phrase; its case does not matter.
 *   startMs: Delay in ms before the first letter appears.
 *   height: The height of the 92-unit letter box in px.
 *   className: Extra classes for the outer span.
 *   endless: Keep morphing until unmount instead of settling after 10 seconds.
 *   flipClassName: Colour classes for a letter that flips away from the rest colour while it morphs.
 */
export function MorphPhrase({
  text,
  height,
  startMs = TYPE_START_MS,
  className,
  endless = false,
  flipClassName = "text-primary",
}: {
  text: string;
  height: number;
  startMs?: number;
  className?: string;
  endless?: boolean;
  flipClassName?: string;
}) {
  const { letters, width } = layoutPhrase(text);
  const { delays, end } = typeDelays(text, startMs);
  // Index of the letter that types next; the caret sits before it. -1 hides the caret.
  const [caret, setCaret] = useState(-1);
  const [active, setActive] = useState<VariantName[]>(() => letters.map(() => "default"));
  const [flipped, setFlipped] = useState<boolean[]>(() => letters.map(() => false));

  useEffect(() => {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
    const still = () => letters.map((): VariantName => "default");
    setActive(still());
    setFlipped(letters.map(() => false));
    if (reduce.matches) {
      setCaret(-1);
      return;
    }
    // The caret steps to each letter as it types, blinks at the end, then goes.
    setCaret(-1);
    const show = setTimeout(() => setCaret(0), Math.max(0, startMs - 100));
    const steps = delays.map((d, i) => setTimeout(() => setCaret(i + 1), d));
    const hide = setTimeout(() => setCaret(-1), end + 200 + SETTLE_MS);
    // The morph waits until the last letter is in, so every letter morphs together.
    let timer: ReturnType<typeof setInterval> | undefined;
    const begin = setTimeout(() => {
      timer = setInterval(tick, MORPH_MS);
    }, end + 200 + SETTLE_MS);
    // Limit square patterns so the phrase stays readable during a morph.
    const tick = () => {
      const picked = pickRandom(letters.length, 2 + Math.floor(Math.random() * 2));
      setFlipped((prev) => flipAt(prev, picked));
      setActive((prev) => {
        const next = [...prev];
        for (const i of picked) {
          let variant = randomOtherVariant(prev[i] ?? "default");
          const glyphs = next.filter((v, j) => v === "glyph" && j !== i).length;
          if (variant === "glyph" && glyphs >= MAX_GLYPHS) {
            variant = prev[i] === "serif" ? "sans" : "serif";
          }
          next[i] = variant;
        }
        return next;
      });
    };
    const stop = () => {
      clearTimeout(begin);
      clearInterval(timer);
      clearTimeout(settle);
      setActive(still());
      setFlipped(letters.map(() => false));
    };
    const settle = endless ? undefined : setTimeout(stop, end + 200 + SETTLE_MS + MORPH_FOR_MS);
    const onChange = () => {
      if (reduce.matches) stop();
    };
    reduce.addEventListener("change", onChange);
    return () => {
      steps.forEach(clearTimeout);
      clearTimeout(show);
      clearTimeout(hide);
      clearTimeout(begin);
      clearInterval(timer);
      clearTimeout(settle);
      reduce.removeEventListener("change", onChange);
    };
    // Restart only when the phrase changes; `letters` is rebuilt on every render.
  }, [text]);

  return (
    <span dir="ltr" role="img" aria-label={text} className={`inline-flex max-w-full select-none ${className ?? ""}`}>
      <svg
        className="h-auto max-w-full overflow-visible"
        width={(height * width) / 92}
        height={height}
        viewBox={`0 0 ${width} 92`}
        fill="currentColor"
        aria-hidden="true"
      >
        {letters.map((letter, li) => (
          <g key={li} transform={`translate(${letter.offset}, 0)`}>
            {/* The outer g owns the offset attribute; a CSS transform on it would replace the offset. */}
            <g
              style={{ animationDelay: `${delays[li]}ms`, transition: COLOR_FADE }}
              className={`${flipped[li] ? flipClassName : ""} motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2 motion-safe:fill-mode-backwards motion-safe:duration-300 motion-safe:ease-out`}
            >
              {VARIANT_NAMES.map((name) => (
                <VariantGroup key={name} variant={name} letter={letter} active={active[li] === name} />
              ))}
            </g>
          </g>
        ))}
        {caret >= 0 && (
          <rect
            x={(letters[caret]?.offset ?? width) - (caret === 0 || caret < letters.length ? 9 : -4)}
            y={0}
            width={4}
            height={92}
            rx={2}
            className="motion-safe:animate-pulse"
          />
        )}
      </svg>
    </span>
  );
}
