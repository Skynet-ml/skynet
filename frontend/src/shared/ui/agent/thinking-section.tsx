"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Brain, CaretRight } from "@/shared/ui/icons";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { formatMsg, msg } from "@/shared/lib/messages";
import { thoughtSeconds } from "@/shared/lib/thinking-segments";

import type { MessageMarkdown as MessageMarkdownComponent } from "./message-markdown";
import { Reveal } from "./reveal";
import { ThinkingDots } from "./thinking-dots";
import type { AgentThinking } from "./types";

// The parser stays out of the first-load chunk, as in agent-bubble, but loads
// when the row mounts, not on the first open. next/dynamic loaded it on open
// behind an empty view: the panel grew to an empty box and the text snapped
// in ~300ms later. Measured, a Suspense text fallback still jumped 35px.
let loadedMarkdown: typeof MessageMarkdownComponent | null = null;
const loadMarkdown = () =>
  import("./message-markdown").then((m) => (loadedMarkdown = m.MessageMarkdown));

// Within this many px of the bottom still counts as "at the bottom", so
// momentum scrolling and fractional positions don't break follow mode.
const STICKY_BOTTOM_SLACK_PX = 48;

interface ThinkingSectionProps {
  thinking: AgentThinking;
  /** A plain step row inside a turn's activity, which owns the padding. */
  compact?: boolean;
  /**
   * The reader's own choice, set by a parent that keeps it, so a row it joins
   * with another keeps it. Undefined until the reader clicks the row.
   */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

// As in Codex, the row reads "Thinking" while the model reasons and only
// "Thought for Ns" after. The summary stays off the row. While the model
// thinks, the row stands open on one line, the newest line of its reasoning,
// and closes by itself when the stretch ends; after that the full text opens
// only on request. A click by the reader wins over both (SKY-1338).
export function ThinkingSection({ thinking, compact = false, open: openProp, onOpenChange }: ThinkingSectionProps) {
  const { reasoning, startedAt, endedAt, streaming } = thinking;
  const isThinking = streaming && !endedAt && Boolean(startedAt);
  const [ownOpen, setOwnOpen] = React.useState<boolean | null>(null);
  // A parent that keeps the choice owns it; this row's own state would
  // follow a row that a steer moved to an earlier turn.
  const choice = onOpenChange ? openProp : ownOpen;
  const open = choice ?? isThinking;
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const stickToBottomRef = React.useRef(true);
  const reduce = useReducedMotion();
  const [Markdown, setMarkdown] = React.useState(() => loadedMarkdown);
  const hasReasoning = Boolean(reasoning);

  React.useEffect(() => {
    if (Markdown || !hasReasoning) return;
    let live = true;
    void loadMarkdown().then((component) => {
      if (live) setMarkdown(() => component);
    });
    return () => {
      live = false;
    };
  }, [Markdown, hasReasoning]);

  // Follow the stream only while the reader is at the bottom, so scrolling
  // up to read earlier reasoning isn't yanked back down by new tokens.
  const handleScroll = React.useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    stickToBottomRef.current =
      el.scrollHeight - el.scrollTop - el.clientHeight < STICKY_BOTTOM_SLACK_PX;
  }, []);

  React.useEffect(() => {
    if (!open) {
      stickToBottomRef.current = true;
      return;
    }
    const el = scrollRef.current;
    if (el && stickToBottomRef.current) el.scrollTop = el.scrollHeight;
  }, [reasoning, open, isThinking]);

  if (!reasoning && !isThinking) return null;

  // Codex shows no live clock on "Thinking", and a plain "Thought" when it has no span to name.
  const thought = endedAt ? thoughtSeconds(startedAt, endedAt) : null;
  const label = isThinking
    ? msg("shared.agent.thinking")
    : thought === null || thought < 1
      ? msg("shared.agent.thought")
      : formatMsg("shared.agent.thought_for", { duration: formatSpan(thought * 1000) });

  return (
    <div className={cn(!compact && "px-4 py-2")}>
      <button
        type="button"
        onClick={() => {
          setOwnOpen(!open);
          onOpenChange?.(!open);
        }}
        disabled={!reasoning}
        aria-expanded={open}
        className={cn(
          "group relative flex w-full items-start gap-2 text-start text-[0.8125rem] leading-5 text-muted-foreground transition-colors enabled:cursor-pointer enabled:hover:text-foreground",
          // In a turn it is one of the activity rows, which sit 4px apart as in Codex.
          compact ? "py-0.5" : "py-1",
        )}
      >
        {isThinking ? (
          <ThinkingDots className="mt-[3px] shrink-0 text-primary" />
        ) : (
          <Brain className="mt-[3px] size-3.5 shrink-0" aria-hidden />
        )}
        {/* "Thinking" fades into "Thought for Ns" instead of snapping. */}
        {/* popLayout lets the new label fade in while the old one fades out,
            so the row is never left with only its icon. */}
        <AnimatePresence mode="popLayout" initial={false}>
          <motion.span
            key={isThinking ? "thinking" : "thought"}
            layout={reduce ? false : "position"}
            initial={reduce ? false : { opacity: 0, filter: "blur(2px)" }}
            animate={{ opacity: 1, filter: "blur(0px)" }}
            exit={reduce ? undefined : { opacity: 0, filter: "blur(2px)" }}
            transition={{ duration: 0.18, ease: [0.2, 0.8, 0.2, 1] }}
            className={cn("truncate", isThinking && "agent-shimmer-text")}
          >
            {label}
          </motion.span>
        </AnimatePresence>
        {reasoning && (
          <CaretRight
            className={cn(
              "mt-1 size-3 shrink-0 transition-[transform,opacity] duration-300",
              open
                ? "rotate-90"
                : "rtl:-scale-x-100 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 [@media(hover:none)]:opacity-100",
            )}
            aria-hidden
          />
        )}
      </button>
      <Reveal open={open && Boolean(reasoning)}>
        {isThinking ? (
          // One line, never the whole text: the reasoning is still moving.
          <p
            data-live-reasoning
            dir="auto"
            className="mb-1.5 truncate ps-5.5 pe-2 text-[0.8125rem] leading-relaxed text-muted-foreground/80"
          >
            {lastLine(reasoning)}
          </p>
        ) : (
          <div
            ref={scrollRef}
            onScroll={handleScroll}
            dir="auto"
            className="mb-1.5 max-h-48 overflow-y-auto ps-5.5 pe-2 text-[0.8125rem] leading-relaxed text-muted-foreground/80 break-words"
          >
            {Markdown ? (
              <Markdown content={reasoning} />
            ) : (
              <span className="whitespace-pre-wrap">{reasoning}</span>
            )}
          </div>
        )}
      </Reveal>
    </div>
  );
}

/**
 * The newest line of the reasoning that has text, as the live row shows it.
 *
 * Args:
 *   text: The reasoning so far.
 *
 * Returns:
 *   That line, trimmed and without bold markers; empty when there is none.
 */
export function lastLine(text: string): string {
  let end = text.length;
  while (end > 0) {
    const start = text.lastIndexOf("\n", end - 1) + 1;
    const line = text.slice(start, end).trim();
    if (line) return line.replace(/\*\*/g, "");
    end = start - 1;
  }
  return "";
}

/** A duration as Codex writes it: "42s", "1m 5s", "1h 2m 3s", in the active locale. Never under 1s. */
export function formatSpan(ms: number): string {
  const total = Math.max(1, Math.floor(ms / 1000));
  const unit = (value: number, u: "hour" | "minute" | "second") =>
    new Intl.NumberFormat(getActiveIntlLocale(), {
      style: "unit",
      unit: u,
      unitDisplay: "narrow",
    }).format(value);
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const parts = [
    hours ? unit(hours, "hour") : "",
    mins ? unit(mins, "minute") : "",
    secs ? unit(secs, "second") : "",
  ].filter(Boolean);
  return parts.join(" ");
}
