"use client";

/** A chat title that writes a new name in one grapheme at a time, as the Claude desktop app does. */

import * as React from "react";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";

const REVEAL_STEP_MS = 30;
// The reveal holds four steps past the last part, so the last part's 90 ms animation ends.
const REVEAL_TAIL_STEPS = 4;
const SWAP_OUT_MS = 200;
// The longest chat title. Keep in sync with TITLE_MAX_CHARS in backend/core/api/routers/generalist_agent.py.
export const TITLE_MAX_CHARS = 200;
// Hebrew, Arabic and the other right-to-left scripts, and Devanagari, Bengali and Thai.
// Their letters join, stack or take marks, so a title in one of them, or any title in a
// right-to-left UI, shows word by word.
const WORD_REVEAL_SCRIPT =
  /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF\u{10800}-\u{10FFF}\u{1E800}-\u{1EFFF}\p{Script=Devanagari}\p{Script=Bengali}\p{Script=Thai}]/u;

type Part = { text: string; slot: number };

/** Return true when the reader asks for reduced motion. */
function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}
type Phase = "idle" | "out" | "revealing";

/**
 * Split a title into the parts that show one after the other.
 *
 * Args:
 *   text: The chat title.
 *
 * Returns:
 *   One part for each grapheme, or for each run of word or space graphemes when the
 *   title has a joining or right-to-left script, or the UI is right-to-left. A part's
 *   slot is the index of its first grapheme, so a word starts at the time its first
 *   letter would.
 */
function revealParts(text: string): Part[] {
  const graphemes =
    typeof Intl.Segmenter === "function"
      ? Array.from(
          new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(text),
          (s) => s.segment,
        )
      : Array.from(text);
  if (getActiveDir() !== "rtl" && !WORD_REVEAL_SCRIPT.test(text)) {
    return graphemes.map((grapheme, slot) => ({ text: grapheme, slot }));
  }
  const parts: Part[] = [];
  graphemes.forEach((grapheme, slot) => {
    const last = parts.at(-1);
    if (last && (grapheme.trim() === "") === (last.text.trim() === "")) last.text += grapheme;
    else parts.push({ text: grapheme, slot });
  });
  return parts;
}

/**
 * A chat title that changes as the session list of the Claude desktop app does: the
 * old title fades out into a blur, then the new one shows one grapheme after the
 * other, each from a blur. The first text shows at once.
 *
 * Args:
 *   text: The title to show.
 *   from: The title the row showed before this component mounted, when it showed one.
 */
export function RevealTitle({ text, from = text }: { text: string; from?: string }) {
  // A row that mounts with a new name (after a rename) writes it in at once:
  // the old title is not on screen, so there is nothing to fade out.
  const [shown, setShown] = React.useState(text);
  const [phase, setPhase] = React.useState<Phase>(() =>
    from !== text && !prefersReducedMotion() ? "revealing" : "idle",
  );
  // A title that changes during a reveal waits for the reveal to end. With
  // reduced motion the new title shows at once, with no fade.
  if (text !== shown && phase === "idle") {
    if (prefersReducedMotion()) setShown(text);
    else setPhase("out");
  }
  const parts = React.useMemo(
    () => (phase === "revealing" ? revealParts(shown) : []),
    [phase, shown],
  );
  // The fade-out ends on the latest title, not on the one it started for.
  const latest = React.useRef(text);
  React.useEffect(() => {
    latest.current = text;
  });

  React.useEffect(() => {
    if (phase === "out") {
      const timer = window.setTimeout(() => {
        if (latest.current === shown) {
          setPhase("idle");
          return;
        }
        setShown(latest.current);
        setPhase("revealing");
      }, SWAP_OUT_MS);
      return () => window.clearTimeout(timer);
    }
    if (phase === "revealing") {
      const steps = (parts.at(-1)?.slot ?? -1) + 1 + REVEAL_TAIL_STEPS;
      // Plain text comes back after the reveal, so the letters shape and truncate as one run.
      const timer = window.setTimeout(() => setPhase("idle"), steps * REVEAL_STEP_MS);
      return () => window.clearTimeout(timer);
    }
  }, [phase, shown, parts]);

  // The visible span comes first in every phase, and keeps its key while the old title
  // fades, so the fade is a transition on the element the reader already sees.
  if (phase === "revealing") {
    return (
      <>
        <span key={shown} aria-hidden="true" className="title-reveal">
          {parts.map((part) => (
            <span key={part.slot} style={{ "--i": part.slot } as React.CSSProperties}>
              {part.text}
            </span>
          ))}
        </span>
        <span className="sr-only">{text}</span>
      </>
    );
  }
  const swapping = phase === "out";
  return (
    <>
      <span
        key={shown}
        aria-hidden={swapping || undefined}
        className="title-swap"
        data-out={swapping && text !== shown ? "" : undefined}
      >
        {shown}
      </span>
      {swapping && <span className="sr-only">{text}</span>}
    </>
  );
}

/**
 * A one-line title that clips at its end with a fade, and no "…". The sidebar's chat and
 * optimization rows and the chat header use it.
 *
 * CSS `text-overflow` jumps one letter at a time and cannot animate. Here the text
 * fades out over a short gradient at the end, so the letters a wider sidebar
 * uncovers fade in pixel by pixel. The fade comes and goes with the sidebar toggle's
 * settle curve when the title starts or stops overflowing.
 *
 * Args:
 *   title: The full title, for the hover tooltip when the title is clipped.
 *   className: Extra classes for the title box.
 *   children: The rendered title.
 */
export function ClippedTitle({
  title,
  className,
  children,
}: {
  title: string;
  className?: string;
  children: React.ReactNode;
}) {
  const boxRef = React.useRef<HTMLSpanElement>(null);
  const textRef = React.useRef<HTMLSpanElement>(null);
  const [clipped, setClipped] = React.useState(false);
  React.useLayoutEffect(() => {
    const box = boxRef.current;
    const text = textRef.current;
    if (!box || !text || typeof ResizeObserver !== "function") return;
    const measure = () => setClipped(text.offsetWidth > box.clientWidth + 1);
    measure();
    // The box resizes with the sidebar; the text resizes on a rename or a reveal.
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    observer.observe(text);
    return () => observer.disconnect();
  }, []);
  return (
    // Only a clipped title needs a tooltip; a fitting one keeps the parent's tip (the header's rename hint).
    <span className="block min-w-0 flex-1" title={clipped ? title : undefined}>
      <span
        ref={boxRef}
        // The fade follows the title's own direction, not the page's (`rtl:` matches any [dir=rtl] ancestor).
        dir="auto"
        className={cn(
          "block overflow-hidden whitespace-nowrap font-medium leading-tight",
          "[mask-image:linear-gradient(to_right,#000_calc(100%-2em),transparent)] [mask-position:left] [mask-repeat:no-repeat]",
          "[&:dir(rtl)]:[mask-image:linear-gradient(to_left,#000_calc(100%-2em),transparent)] [&:dir(rtl)]:[mask-position:right]",
          "transition-[mask-size] duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none",
          // A wider mask pushes the fade past the end, so a title that fits shows whole.
          clipped ? "[mask-size:100%_100%]" : "[mask-size:calc(100%+2em)_100%]",
          className,
        )}
      >
        <span ref={textRef} className="inline-block">
          {children}
        </span>
      </span>
    </span>
  );
}
