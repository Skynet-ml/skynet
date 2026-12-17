"use client";

import { useEffect, useState } from "react";

import { pickRandom, randomOtherVariant, VariantGroup, type VariantName } from "@/shared/ui/animated-wordmark";
import { layoutPhrase, VARIANT_NAMES } from "./wordmark-alphabet";

const MORPH_MS = 250;
const MORPH_FOR_MS = 10_000;
const MAX_GLYPHS = 2;
const TYPE_START_MS = 350;
const TYPE_LETTER_MS = 55;
const TYPE_PAUSE_MS = 550;

/** Return the delay in ms before each letter of `text` appears: one by one, with a pause between words. */
function typeDelays(text: string): number[] {
  const delays: number[] = [];
  let at = TYPE_START_MS;
  for (const word of text.split(/\s+/).filter(Boolean)) {
    for (let i = 0; i < word.length; i++, at += TYPE_LETTER_MS) delays.push(at);
    at += TYPE_PAUSE_MS;
  }
  return delays;
}

/**
 * Draw `text` in the wordmark letters at `height` px. The letters appear one by one,
 * with a pause between words. Morph 2 or 3 letters every
 * 250 ms for the first 10 seconds, then show the default letters. With reduced motion
 * the letters stay still. Check `canMorphPhrase(text, locale)` before you use it.
 *
 * Args:
 *   text: The phrase; its case does not matter.
 *   height: The height of the 92-unit letter box in px.
 *   className: Extra classes for the outer span.
 */
export function MorphPhrase({
  text,
  height,
  className,
}: {
  text: string;
  height: number;
  className?: string;
}) {
  const { letters, width } = layoutPhrase(text);
  const delays = typeDelays(text);
  const [active, setActive] = useState<VariantName[]>(() => letters.map(() => "default"));

  useEffect(() => {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
    const still = () => letters.map((): VariantName => "default");
    setActive(still());
    if (reduce.matches) return;
    // Limit square patterns so the phrase stays readable during a morph.
    const timer = setInterval(() => {
      setActive((prev) => {
        const next = [...prev];
        for (const i of pickRandom(prev.length, 2 + Math.floor(Math.random() * 2))) {
          let variant = randomOtherVariant(prev[i] ?? "default");
          const glyphs = next.filter((v, j) => v === "glyph" && j !== i).length;
          if (variant === "glyph" && glyphs >= MAX_GLYPHS) {
            variant = prev[i] === "serif" ? "sans" : "serif";
          }
          next[i] = variant;
        }
        return next;
      });
    }, MORPH_MS);
    const stop = () => {
      clearInterval(timer);
      clearTimeout(settle);
      setActive(still());
    };
    const settle = setTimeout(stop, MORPH_FOR_MS);
    const onChange = () => {
      if (reduce.matches) stop();
    };
    reduce.addEventListener("change", onChange);
    return () => {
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
              className="motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2 motion-safe:fill-mode-backwards motion-safe:duration-300 motion-safe:ease-out"
              style={{ animationDelay: `${delays[li]}ms` }}
            >
              {VARIANT_NAMES.map((name) => (
                <VariantGroup key={name} variant={name} letter={letter} active={active[li] === name} />
              ))}
            </g>
          </g>
        ))}
      </svg>
    </span>
  );
}
