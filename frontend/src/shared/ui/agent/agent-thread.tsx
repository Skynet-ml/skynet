"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { cn } from "@/shared/lib/utils";
import { ArrowDown } from "@/shared/ui/icons";

import { ReplyLoop } from "./reply-loop";
import { isNearBottom, THREAD_JUMP_EVENT } from "./scroll-position";
import { TooltipButton } from "@/shared/ui/tooltip-button";

// A jump ends when the thread stops scrolling for this long.
const JUMP_IDLE_MS = 150;

interface AgentThreadProps {
  children: React.ReactNode;
  scrollDeps?: readonly unknown[];
  /** Changes when the user sends a message; the thread then follows the bottom again. */
  followKey?: unknown;
  /** The saved chat on view, or null while it loads; a new one opens where Settings > Chat says. */
  openKey?: string | null;
  emptyState?: React.ReactNode;
  isEmpty?: boolean;
  /** The agent is writing a reply; the jump-to-latest button plays the reply loop. */
  streaming?: boolean;
  className?: string;
  /** Line the messages up with a composer in CHAT_COLUMN, with empty space on both sides. */
  column?: boolean;
  /** What floats over the thread, such as the user message rail; given the scroll box. */
  overlay?: (scrollBox: HTMLDivElement | null) => React.ReactNode;
}

/**
 * The composer column: at most `--chat-width` of content (Settings > Chat, 48rem by default)
 * plus a gutter on each side, 0.75rem and 1.25rem from `md`, so the composer is centred.
 */
export const CHAT_COLUMN =
  "mx-auto w-full max-w-[calc(var(--chat-width,48rem)+1.5rem)] px-3 md:max-w-[calc(var(--chat-width,48rem)+2.5rem)] md:px-5";

/**
 * CHAT_COLUMN's content edges inside the scroll box. The side is measured from the thread
 * (cqw), and the end side gives back what the scrollbar takes (100cqw - 100%), so a
 * scrollbar no wider than the side moves no edge.
 */
const THREAD_COLUMN =
  "[--chat-side:max(0.75rem,(100cqw-var(--chat-width,48rem))/2)] md:[--chat-side:max(1.25rem,(100cqw-var(--chat-width,48rem))/2)] ps-(--chat-side) pe-[calc(var(--chat-side)-(100cqw-100%))]";

export function AgentThread({
  children,
  scrollDeps = [],
  followKey,
  openKey = null,
  emptyState,
  isEmpty,
  streaming = false,
  className,
  column = false,
  overlay,
}: AgentThreadProps) {
  const scrollRef = React.useRef<HTMLDivElement>(null);
  // The overlay gets the scroll box as state, as render code must not read a ref.
  const [scrollBox, setScrollBox] = React.useState<HTMLDivElement | null>(null);
  const setScrollRef = React.useCallback((el: HTMLDivElement | null) => {
    scrollRef.current = el;
    setScrollBox(el);
  }, []);
  // Follow the stream only while the user is at the bottom. Once they scroll
  // up to read history their position persists — new tokens and re-renders
  // must not yank them back down. Scrolling back to the bottom re-engages
  // following. The programmatic pin below lands at distance 0, so it keeps
  // the flag true rather than fighting the user.
  const stickToBottomRef = React.useRef(true);
  const [atBottom, setAtBottom] = React.useState(true);

  const jumpTimer = React.useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const readPosition = React.useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    stickToBottomRef.current = isNearBottom(el);
    setAtBottom(stickToBottomRef.current);
  }, []);

  const endJump = React.useCallback(() => {
    clearTimeout(jumpTimer.current);
    jumpTimer.current = undefined;
  }, []);

  // A smooth jump up starts near the bottom, where a new token would pin the thread and
  // stop the jump. So following stays off until the jump comes to rest.
  const startJump = React.useCallback(() => {
    clearTimeout(jumpTimer.current);
    stickToBottomRef.current = false;
    jumpTimer.current = setTimeout(() => {
      jumpTimer.current = undefined;
      readPosition();
    }, JUMP_IDLE_MS);
  }, [readPosition]);

  React.useEffect(() => {
    scrollBox?.addEventListener(THREAD_JUMP_EVENT, startJump);
    return () => {
      scrollBox?.removeEventListener(THREAD_JUMP_EVENT, startJump);
      endJump();
    };
  }, [scrollBox, startJump, endJump]);

  const handleScroll = React.useCallback(() => {
    if (jumpTimer.current === undefined) return readPosition();
    startJump();
    if (scrollRef.current) setAtBottom(isNearBottom(scrollRef.current));
  }, [readPosition, startJump]);

  // A send means the user wants to see the reply, even when they were reading
  // history. This effect runs before the pin below, so the pin follows; the
  // scroll event from the pin then clears the jump button.
  React.useEffect(() => {
    endJump();
    stickToBottomRef.current = true;
  }, [followKey, endJump]);

  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (stickToBottomRef.current) el.scrollTop = el.scrollHeight;
    // A chat that shrinks (a reset, a new chat) can end at the bottom
    // without a scroll event.
    else if (jumpTimer.current === undefined && isNearBottom(el)) handleScroll();
  }, [children, scrollDeps, handleScroll]);

  // Runs after the pin above, so a chat that opens can leave the end. A chat that still
  // writes its reply stays at the end, as the user's own first message makes a chat too.
  const openedRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el || openKey === openedRef.current) return;
    const last = openKey ? [...el.querySelectorAll("[data-user-message]")].at(-1) : undefined;
    if (openKey && !last) return;
    openedRef.current = openKey;
    if (!last || streaming || !readDevicePrefs().openAtLastMessage) return;
    // 16 px matches the thread's padding, as a jump from the rail does.
    el.scrollTop += last.getBoundingClientRect().top - el.getBoundingClientRect().top - 16;
    readPosition();
  }, [openKey, streaming, children, readPosition]);

  // Siblings mounting below the thread (answer choices, a growing composer)
  // shrink this box AFTER the effect above ran, sliding the last lines — the
  // question the user must answer — out of view. Follow mode re-pins on any
  // box resize so the bottom stays the bottom.
  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      if (stickToBottomRef.current) el.scrollTop = el.scrollHeight;
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const jumpToLatest = React.useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    endJump();
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollTo({ top: el.scrollHeight, behavior: reduceMotion ? "auto" : "smooth" });
  }, [endJump]);

  return (
    <div className={cn("relative flex min-h-0 flex-1 flex-col", column && "@container")}>
      {/* Containment is per-surface: overlay panels pass `overscroll-contain`
          via className so scrolling never chains to the page behind them;
          embedded surfaces keep the default fall-through so a short thread is
          not a dead zone for page scrolling. */}
      <div
        ref={setScrollRef}
        data-agent-thread
        onScroll={handleScroll}
        className={cn(
          "flex-1 min-h-0 overflow-y-auto",
          column ? "overflow-x-hidden" : "px-4",
          className,
        )}
      >
        {/* The vertical padding sits on an inner box: on the scroll box itself, a code
            block's sticky header stops below the top padding and code scrolls above it. */}
        <div className={cn("space-y-5 py-4", column && THREAD_COLUMN, isEmpty && "h-full")}>
          {isEmpty && emptyState}
          {children}
        </div>
      </div>
      {overlay?.(scrollBox)}
      {!atBottom && (
        <div className="pointer-events-none absolute inset-x-0 bottom-3 flex justify-center">
          <TooltipButton tooltip={msg("agent.jump_latest.label")} side="top">
            <button
              type="button"
              onClick={jumpToLatest}
              aria-label={msg("agent.jump_latest.label")}
              className={cn(
                "group pointer-events-auto relative animate-in fade-in-0 zoom-in-75 [--tw-animation-duration:120ms] motion-reduce:animate-none grid size-8 place-items-center rounded-soft border bg-background shadow-sm",
                "text-muted-foreground press duration-150 ease-out hover:bg-accent hover:text-foreground motion-reduce:transition-none",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                streaming ? "border-primary/40 text-primary" : "border-border",
              )}
            >
              {streaming && (
                // Hover and keyboard focus swap the reply loop for the arrow the click acts on.
                <ReplyLoop className="absolute inset-0.5 transition-opacity duration-150 group-hover:opacity-0 group-focus-visible:opacity-0" />
              )}
              <ArrowDown
                aria-hidden
                className={cn(
                  "size-3.5 transition-[opacity,translate] duration-150 ease-out motion-safe:group-hover:translate-y-0.5",
                  streaming && "opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100",
                )}
              />
            </button>
          </TooltipButton>
        </div>
      )}
    </div>
  );
}
