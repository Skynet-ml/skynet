"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";

// Codex's command output: at most 144px tall, held at its newest line, with
// the edge that has more text past it faded out over 2rem.
const OUTPUT_FADE = "2rem";

/** The CSS mask that fades the output's top and bottom edges when text runs past them. */
export function outputMask(top: boolean, bottom: boolean): string | undefined {
  if (!top && !bottom) return undefined;
  return `linear-gradient(to bottom, ${top ? "transparent" : "#000"}, #000 ${top ? OUTPUT_FADE : "0px"}, #000 calc(100% - ${bottom ? OUTPUT_FADE : "0px"}), ${bottom ? "transparent" : "#000"})`;
}

const ERROR_TONE =
  "border-[#9B2C1F]/20 dark:border-[#ec7764]/20 bg-[#FCEFEB]/60 dark:bg-[#463833]/60 text-[#7A1E13] dark:text-[#ffb2a0]";

/**
 * A tool's text output, as Codex shows a command's: monospace, at most 144px
 * tall, opened at its newest line and following new text unless the reader
 * scrolled up, with the edge that has more text past it faded.
 */
export function OutputBox({
  text,
  isError = false,
  bare = false,
  testId,
  className,
}: {
  text: string;
  isError?: boolean;
  /** No frame of its own, for a box inside the command frame. */
  bare?: boolean;
  testId?: string;
  className?: string;
}) {
  const ref = React.useRef<HTMLPreElement>(null);
  const follow = React.useRef(true);
  const [edges, setEdges] = React.useState({ top: false, bottom: false });
  const measure = (el: HTMLPreElement) => {
    const top = el.scrollTop > 1;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight > 1;
    setEdges((prev) => (prev.top === top && prev.bottom === bottom ? prev : { top, bottom }));
  };
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (follow.current) el.scrollTop = el.scrollHeight;
    measure(el);
  }, [text]);
  const mask = outputMask(edges.top, edges.bottom);
  return (
    <pre
      ref={ref}
      dir="ltr"
      data-testid={testId}
      onScroll={(e) => {
        const el = e.currentTarget;
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8;
        measure(el);
      }}
      style={mask ? { maskImage: mask, WebkitMaskImage: mask } : undefined}
      className={cn(
        "max-h-36 overflow-y-auto whitespace-pre-wrap break-words p-2 font-mono text-[0.6875rem]/[1.55]",
        !bare && "rounded-lg border",
        !bare && (isError ? ERROR_TONE : "border-border/40 bg-background/70 text-foreground/90"),
        bare && (isError ? "text-[#7A1E13] dark:text-[#ffb2a0]" : "text-foreground/90"),
        className,
      )}
    >
      {text}
    </pre>
  );
}
