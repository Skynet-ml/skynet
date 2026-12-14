"use client";

import { useEffect, useState } from "react";

import {
  type LetterDef,
  pickRandom,
  randomOtherVariant,
  VariantGroup,
  VARIANT_NAMES,
  type VariantName,
} from "@/shared/ui/animated-wordmark";
import { ALPHABET, KERNING, LETTER_GAP, WORD_GAP } from "./wordmark-alphabet";

const MORPH_MS = 250;
const MORPH_FOR_MS = 10_000;
const MAX_GLYPHS = 2;

/**
 * Say whether every character of `text`, in uppercase, has a morph letter.
 *
 * Args:
 *   text: The phrase to draw.
 *
 * Returns:
 *   True when MorphPhrase can draw the phrase.
 */
export function canMorphPhrase(text: string): boolean {
  const upper = text.toUpperCase().replaceAll("’", "'");
  return upper.trim() !== "" && [...upper].every((c) => c === " " || Object.hasOwn(ALPHABET, c));
}

/** Lay the phrase out left to right; return its letters at their offsets and the total width. */
function layout(text: string): { letters: LetterDef[]; width: number } {
  const letters: LetterDef[] = [];
  let x = 0;
  for (const [w, word] of text.toUpperCase().replaceAll("’", "'").split(/\s+/).filter(Boolean).entries()) {
    if (w > 0) x += WORD_GAP - LETTER_GAP;
    for (let i = 0; i < word.length; i++) {
      const char = word[i]!;
      const letter = ALPHABET[char]!;
      letters.push({ offset: x, variants: letter.variants, evenodd: letter.evenodd });
      x += letter.width + LETTER_GAP + (KERNING[word.slice(i, i + 2)] ?? 0);
    }
  }
  return { letters, width: Math.max(0, x - LETTER_GAP) };
}

/**
 * Draw `text` in the wordmark letters at `height` px and morph 2 or 3 letters every
 * 250 ms for the first 10 seconds, then show the default letters. With reduced motion
 * the letters stay still. Check `canMorphPhrase(text)` before you use it.
 *
 * Args:
 *   text: The phrase; its case does not matter.
 *   height: The cap height in px.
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
  const { letters, width } = layout(text);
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
            {VARIANT_NAMES.map((name) => (
              <VariantGroup key={name} variant={name} letter={letter} active={active[li] === name} />
            ))}
          </g>
        ))}
      </svg>
    </span>
  );
}
