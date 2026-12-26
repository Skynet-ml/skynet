"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Brain, CaretRight } from "@/shared/ui/icons";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { thoughtSeconds } from "@/shared/lib/thinking-segments";

import type { MessageMarkdown as MessageMarkdownComponent } from "./message-markdown";
import { DISCLOSURE, Reveal } from "./reveal";
import { ThinkingDots } from "./thinking-dots";
import { LiveToolText } from "./tool-names";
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

// The live line keeps at most this many of the newest characters. A long
// paragraph streams with no line break; the cap only bounds the DOM text. It is
// wider than any row, so the CSS clip, not this cut, decides where the visible
// line starts and the line fills the row's full width at any viewport size.
const LIVE_TAIL_CHARS = 1000;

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
// thinks, the row stands open on one line, the newest heading of its
// reasoning or else its newest line, and closes by itself when the stretch
// ends; after that the full text opens only on request, or by itself when
// Settings > Chat says so. A click by the reader wins over all (SKY-1338).
export function ThinkingSection({ thinking, compact = false, open: openProp, onOpenChange }: ThinkingSectionProps) {
  const { reasoning, startedAt, endedAt, streaming } = thinking;
  const isThinking = streaming && !endedAt && Boolean(startedAt);
  const [ownOpen, setOwnOpen] = React.useState<boolean | null>(null);
  // A parent that keeps the choice owns it; this row's own state would
  // follow a row that a steer moved to an earlier turn.
  const choice = onOpenChange ? openProp : ownOpen;
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const stickToBottomRef = React.useRef(true);
  const reduce = useReducedMotion();
  const { showThinking } = useDevicePrefs();
  const [Markdown, setMarkdown] = React.useState(() => loadedMarkdown);
  const hasReasoning = Boolean(reasoning);
  // Empty when no line has text yet (only a fence or bare markup): the row
  // then stays shut under its "Thinking" label, never open on a blank line.
  const newest = isThinking ? scanLines(reasoning, true) : null;
  const line = newest ? newest.heading || newest.last : "";
  const live = liveTail(line);
  // A line of a code block is code: a tool name in it stays as it is.
  const liveCode = Boolean(newest && !newest.heading && newest.code);
  // The whole line decides, not its cut tail, so a long line does not flip
  // direction when the tail starts inside a word in another script.
  const liveRtl = rtlText(line);
  const open = choice ?? (Boolean(live) || showThinking);
  // A live row with no line to show stays shut, also when the reader opened it.
  const expanded = open && (isThinking ? Boolean(live) : Boolean(reasoning));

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
        aria-expanded={expanded}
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
              "mt-1 size-3 shrink-0 rtl:-scale-x-100 transition-[rotate,opacity] duration-200 motion-reduce:transition-none",
              expanded
                ? "rotate-90 rtl:-rotate-90"
                : "opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 [@media(hover:none)]:opacity-100",
            )}
            aria-hidden
          />
        )}
      </button>
      <Reveal open={expanded}>
        <Grow>
          {isThinking ? (
            // One line, never the whole text: the reasoning is still moving.
            // The clip box runs against the text's direction, so a line that
            // does not fit keeps its end in view and gets the "…" at its
            // start. The block starts under the label, as the full text does.
            // A line that fits sits at the row's start edge, whatever the
            // line's own direction: the physical left/right is set on the
            // paragraph and inherits into the clip box. Chromium does not
            // support `text-align: match-parent`, so `start` there resolved
            // against the clip box's reversed direction.
            <p
              data-live-reasoning
              className="mb-1.5 ps-5.5 pe-2 text-[0.8125rem] leading-relaxed text-muted-foreground/80 ltr:text-left rtl:text-right"
            >
              <span
                data-live-clip
                dir={liveRtl ? "ltr" : "rtl"}
                className="block overflow-hidden text-ellipsis whitespace-nowrap"
              >
                <bdi dir={liveRtl ? "rtl" : "ltr"}>
                  {/* A cut line may start inside code, so its ticks no longer pair. */}
                  {liveCode ? live : <LiveToolText text={live === line ? live : live.replaceAll("`", "")} />}
                </bdi>
              </span>
            </p>
          ) : (
            <div
              ref={scrollRef}
              onScroll={handleScroll}
              dir="auto"
              className="mb-1.5 max-h-48 overflow-y-auto ps-5.5 pe-2 text-[0.8125rem] leading-relaxed text-muted-foreground/80 break-words"
            >
              {Markdown ? (
                <Markdown content={reasoning} toolNames />
              ) : (
                <span className="whitespace-pre-wrap">{reasoning}</span>
              )}
            </div>
          )}
        </Grow>
      </Reveal>
    </div>
  );
}

/**
 * Ease the content's height when it changes under an open row, as when the
 * live line gives way to the full reasoning. Reveal moves only on open and
 * close, so without this the row would jump.
 *
 * Args:
 *   children: The content, which may change height.
 *
 * Returns:
 *   The content in a box that follows its height with Reveal's motion.
 */
function Grow({ children }: { children: React.ReactNode }) {
  const inner = React.useRef<HTMLDivElement>(null);
  const [height, setHeight] = React.useState<number | "auto">("auto");
  const reduce = useReducedMotion();
  React.useLayoutEffect(() => {
    const el = inner.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => setHeight(el.offsetHeight));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return (
    <motion.div
      initial={false}
      animate={{ height }}
      // Reveal's disclosure timing, so a height change reads as the same motion.
      transition={reduce ? { duration: 0 } : DISCLOSURE}
      className="overflow-hidden"
    >
      <div ref={inner}>{children}</div>
    </motion.div>
  );
}

// The right-to-left blocks: Hebrew through Arabic Extended-A (Arabic,
// Syriac, Thaana, NKo, Samaritan, Mandaic and the supplements), the Hebrew
// and Arabic presentation forms, and the RTL supplementary planes.
const RTL_LETTER = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF\u{10800}-\u{10FFF}\u{1E800}-\u{1EFFF}]/u;

/**
 * Whether a line reads right to left, by its first letter, as
 * ``dir="auto"`` decides.
 *
 * Args:
 *   line: The text.
 *
 * Returns:
 *   True when the first letter is in a right-to-left script.
 */
export function rtlText(line: string): boolean {
  const first = /\p{L}/u.exec(line)?.[0];
  return first !== undefined && RTL_LETTER.test(first);
}

/**
 * The line the live row shows, as Codex picks its live label: the newest
 * heading of the reasoning (a "#" heading, or a line that is only bold and
 * starts a paragraph), outside code fences; with none, the newest line.
 *
 * Args:
 *   text: The reasoning so far.
 *
 * Returns:
 *   That heading or line as plain text; empty when no line has text.
 */
export function liveLine(text: string): string {
  const { heading, last } = scanLines(text);
  return heading || last;
}

/**
 * The newest line of the reasoning that has text.
 *
 * Args:
 *   text: The reasoning so far.
 *
 * Returns:
 *   That line, trimmed and without markdown markup (fences, headings, list
 *   and quote markers, "**" bold, code ticks); inside an open code fence, the
 *   raw line. Empty when there is none.
 */
export function lastLine(text: string): string {
  return scanLines(text).last;
}

/**
 * Walk the reasoning's lines once, tracking code fences and paragraphs.
 *
 * Args:
 *   text: The reasoning so far.
 *   ticks: Keep the code ticks of a line outside code fences.
 *
 * Returns:
 *   The newest heading outside code fences and the newest line with text,
 *   both as plain text; each empty when there is none. `code` says that the
 *   newest line is in a code fence.
 */
function scanLines(text: string, ticks = false): { heading: string; last: string; code: boolean } {
  let heading = "";
  let last = "";
  let code = false;
  let fenced = false;
  let inParagraph = false;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (/^(```|~~~)/.test(line)) {
      fenced = !fenced;
      inParagraph = false;
      continue;
    }
    if (fenced) {
      // Code is not markdown: "- x" or "**kwargs" there are code, kept as is.
      if (line) [last, code] = [line, true];
      continue;
    }
    if (!line) {
      inParagraph = false;
      continue;
    }
    const plain = plainLine(line, ticks);
    if (plain) [last, code] = [plain, false];
    const atx = /^#{1,6}\s/.test(line);
    if (atx || (!inParagraph && BOLD_LINE.test(line))) heading = plain || heading;
    inParagraph = !atx;
  }
  return { heading, last, code };
}

// A line that is only bold, as a model writes a heading: "**Reading files**".
const BOLD_LINE = /^\*\*[^*]+\*\*$/;

/**
 * One line of markdown, outside a code fence, as plain text.
 *
 * Args:
 *   line: The raw line.
 *   ticks: Keep the code ticks.
 *
 * Returns:
 *   The line without its markup, trimmed; empty for a rule ("---") or a lone
 *   marker ("-", "**"). A heading keeps a leading number, so "## 1. Setup"
 *   and "**1. Setup**" both read "1. Setup".
 */
function plainLine(line: string, ticks: boolean): string {
  const text = line.trim();
  const heading = /^#{1,6}\s/.test(text) || BOLD_LINE.test(text);
  let plain = text.replace(/^#{1,6}\s+/, "").replace(/^>\s*/, "");
  // A marker with no text yet ("2." as it streams) leaves nothing; "2.5" keeps its digits.
  if (!heading) plain = plain.replace(/^(?:[-*+]|\d+[.)])(?:\s+|$)/, "");
  // Not "__": it is also part of names such as __init__.py.
  plain = plain.replace(ticks ? /\*\*/g : /\*\*|`/g, "").trim();
  return /^[-*_+=#>`\s]*$/.test(plain) ? "" : plain;
}

/**
 * The end of a long line, with an ellipsis where it was cut.
 *
 * Args:
 *   line: The live line.
 *
 * Returns:
 *   The line itself when short; otherwise "…" and its newest characters,
 *   never half of a surrogate pair, a lone combining mark or a lone ZWJ.
 */
export function liveTail(line: string): string {
  if (line.length <= LIVE_TAIL_CHARS) return line;
  let tail = line.slice(-LIVE_TAIL_CHARS);
  if (/^[\uDC00-\uDFFF]/.test(tail)) tail = tail.slice(1);
  // A cut can start inside a cluster: a Hebrew point or a joined emoji's
  // ZWJ would then show on its own.
  tail = tail.replace(/^[\p{M}\u200D]+/u, "");
  return `…${tail.trimStart()}`;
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
