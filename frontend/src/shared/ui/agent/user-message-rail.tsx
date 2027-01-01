"use client";

import * as React from "react";
import { motion, useReducedMotion } from "motion/react";

import { commandOf, hasKeyRules } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";

import { THREAD_JUMP_EVENT } from "./scroll-position";
import { RAIL_MIN_ITEMS, currentRange, markProgress } from "./message-rail";

/** One user message on the rail; `index` is its place in the chat's messages. */
export interface RailItem {
  index: number;
  /** The message's first line; an edit changes it, so it keys the rail's order. */
  label: string;
  /** The whole message, for the hover card's title. */
  text: string;
  /** The replies to it, for the hover card's preview; empty while none came. */
  reply: string;
}

/** True for the previous user message, false for the next one, null for another key. */
function fixedStep(e: KeyboardEvent): boolean | null {
  if (!e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || fromEditable(e.target)) return null;
  return e.key === "ArrowUp" ? true : e.key === "ArrowDown" ? false : null;
}

function ruledStep(e: KeyboardEvent): boolean | null {
  const command = commandOf(e);
  return command === "thread.previousTurn" ? true : command === "thread.nextTurn" ? false : null;
}

// Codex's mark: a 26 px line that rests at 6 px and grows to full length.
const LINE = 26;
const REST = 6 / LINE;
const EASE_OUT = "cubic-bezier(0.23, 1, 0.32, 1)";
// Codex opens the card after a short rest on a mark.
const CARD_DELAY_MS = 150;
// Codex cuts a long reply before it clamps it, so the card never lays out a whole essay.
const LONG_REPLY = 1024;
const REPLY_CUT = 384;
// Alt+Up and Alt+Down skip a turn whose top is this close to the top of the thread.
const KEY_TOLERANCE = 24;

/** The reply text the card shows: a long reply is cut first, as in Codex. */
export function replyPreview(reply: string): string {
  const text = reply.trim();
  return text.length >= LONG_REPLY ? text.slice(0, REPLY_CUT) : text;
}

/** Whether the key event comes from a field the user types in. */
function fromEditable(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName);
}

/**
 * Codex's user message rail: a column of short marks in the empty space at the start of
 * the chat column, one for each user message. A mark grows on hover with its neighbors and
 * shows a card with the message and the start of its reply. A click scrolls smoothly to its
 * turn, as the jump-to-latest button does, and dragging along the rail scrubs through the turns. Alt+Up and Alt+Down step through the turns from the keyboard.
 */
export function UserMessageRail({
  items,
  scrollBox,
}: {
  items: readonly RailItem[];
  /** The thread's scroll box. */
  scrollBox: HTMLElement | null;
}) {
  const reduceMotion = useReducedMotion();
  const listRef = React.useRef<HTMLDivElement>(null);
  const [pointed, setPointed] = React.useState<number | null>(null);
  const [scrubbing, setScrubbing] = React.useState(false);
  const [card, setCard] = React.useState<number | null>(null);
  const [cardTop, setCardTop] = React.useState(0);
  const cardTimer = React.useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const scrub = React.useRef<{ last: number; moved: boolean } | null>(null);
  const swallowClick = React.useRef(false);
  // A streamed token makes new items with the same user messages. The key keeps `order`,
  // and so the observer, until a user message changes.
  const orderKey = JSON.stringify(items.map((item) => [item.index, item.label]));
  const order = React.useMemo(
    () => (JSON.parse(orderKey) as Array<[number, string]>).map(([index]) => index),
    [orderKey],
  );
  const [current, setCurrent] = React.useState<ReadonlySet<number>>(() => new Set(order.slice(-1)));
  const shown = items.length >= RAIL_MIN_ITEMS;
  const count = new Intl.NumberFormat(getActiveIntlLocale());

  // The marks of the turns on screen are current; 16 px off the top keeps a turn that only
  // shows its last line from counting.
  React.useEffect(() => {
    const root = scrollBox;
    if (!root || !shown) return;
    const visible = new Set<number>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.target.isConnected) continue;
          const index = Number((entry.target as HTMLElement).dataset.userMessage);
          if (entry.isIntersecting) visible.add(index);
          else visible.delete(index);
        }
        setCurrent(currentRange(order, visible));
      },
      { root, rootMargin: "-16px 0px 0px 0px" },
    );
    // An edit unmounts the later turns, and a cancel mounts them again as new nodes with
    // the same order, so the observer follows the thread's nodes, not only `order`.
    const observed = new Set<HTMLElement>();
    const sync = () => {
      for (const el of observed) {
        if (el.isConnected) continue;
        observer.unobserve(el);
        observed.delete(el);
        visible.delete(Number(el.dataset.userMessage));
      }
      root.querySelectorAll<HTMLElement>("[data-user-message]").forEach((el) => {
        if (observed.has(el)) return;
        observed.add(el);
        observer.observe(el);
      });
    };
    sync();
    const mutations = new MutationObserver(sync);
    mutations.observe(root, { childList: true, subtree: true });
    return () => {
      mutations.disconnect();
      observer.disconnect();
    };
  }, [scrollBox, order, shown]);

  // A long rail scrolls itself to keep the first current mark in view.
  React.useEffect(() => {
    const list = listRef.current;
    if (!list || scrubbing) return;
    const mark = list.querySelector<HTMLElement>('[aria-current="true"]');
    if (!mark) return;
    if (mark.offsetTop < list.scrollTop) list.scrollTop = mark.offsetTop;
    else if (mark.offsetTop + mark.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = mark.offsetTop + mark.offsetHeight - list.clientHeight;
  }, [current, scrubbing]);

  // The card sits beside its mark, centred on it, and follows the rail when it scrolls.
  React.useLayoutEffect(() => {
    const list = listRef.current;
    if (card == null || !list) return;
    const mark = list.querySelector<HTMLElement>(`[data-rail-position="${card}"]`);
    if (mark) setCardTop(list.offsetTop + mark.offsetTop - list.scrollTop + mark.offsetHeight / 2);
  }, [card, current]);

  React.useEffect(() => () => clearTimeout(cardTimer.current), []);

  const jump = React.useCallback(
    (index: number, mode: "click" | "scrub") => {
      const root = scrollBox;
      const turn = root?.querySelector<HTMLElement>(`[data-user-message="${index}"]`);
      if (!root || !turn) return;
      // The thread scrolls by itself, so the page around it stays put; 16 px matches its padding.
      const offset = turn.getBoundingClientRect().top - root.getBoundingClientRect().top;
      const smooth = mode === "click" && !reduceMotion;
      root.dispatchEvent(new Event(THREAD_JUMP_EVENT));
      root.scrollTo({ top: root.scrollTop + offset - 16, behavior: smooth ? "smooth" : "instant" });
      if (mode === "scrub") return;
      // The bubble lights up and fades back to its own colour, so the eye finds the turn.
      const bubble = turn.querySelector<HTMLElement>("[data-user-message-bubble]");
      if (!bubble || reduceMotion) return;
      const base = getComputedStyle(bubble).backgroundColor;
      const lit = `color-mix(in srgb, var(--color-foreground) 14%, ${base})`;
      bubble.animate(
        [
          { backgroundColor: lit, offset: 0 },
          { backgroundColor: lit, offset: 0.35 },
          { backgroundColor: base },
        ],
        { duration: 1400, easing: EASE_OUT },
      );
    },
    [scrollBox, reduceMotion],
  );

  // Alt+Up and Alt+Down step to the previous and next user message, outside text fields. The
  // user's own rules can set other keys, also for a text field.
  React.useEffect(() => {
    const root = scrollBox;
    if (!root || !shown) return;
    const onKey = (e: KeyboardEvent) => {
      const back = hasKeyRules() ? ruledStep(e) : fixedStep(e);
      if (back === null || e.defaultPrevented) return;
      const top = root.getBoundingClientRect().top + 16;
      const turns = [...root.querySelectorAll<HTMLElement>("[data-user-message]")].map((el) => ({
        index: Number(el.dataset.userMessage),
        at: el.getBoundingClientRect().top - top,
      }));
      const target =
        back
          ? turns.filter((t) => t.at < -KEY_TOLERANCE).at(-1)
          : turns.find((t) => t.at > KEY_TOLERANCE);
      if (!target) return;
      e.preventDefault();
      jump(target.index, "click");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [scrollBox, shown, jump]);

  if (!shown) return null;

  // A card already open moves to the next mark at once; a closed one waits for a short rest.
  const point = (position: number) => {
    setPointed(position);
    clearTimeout(cardTimer.current);
    if (card != null) setCard(position);
    else cardTimer.current = setTimeout(() => setCard(position), CARD_DELAY_MS);
  };

  const closeCard = () => {
    clearTimeout(cardTimer.current);
    setCard(null);
  };

  // The mark under the pointer, read at the rail's middle so a drag that drifts sideways still scrubs.
  const markAt = (clientY: number) => {
    const list = listRef.current;
    if (!list) return null;
    const box = list.getBoundingClientRect();
    const y = Math.min(Math.max(clientY, box.top + 1), box.bottom - 1);
    const mark = document
      .elementFromPoint(box.left + box.width / 2, y)
      ?.closest<HTMLElement>("[data-rail-position]");
    return mark ? Number(mark.dataset.railPosition) : null;
  };

  const endScrub = () => {
    if (scrub.current?.moved) {
      // The click that ends a drag must not jump again, smoothly, to the same turn.
      swallowClick.current = true;
      setTimeout(() => (swallowClick.current = false), 0);
    }
    scrub.current = null;
    setScrubbing(false);
  };

  return (
    <motion.nav
      aria-label={msg("shared.agent.rail_label")}
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: reduceMotion ? 0 : 0.15 }}
      className="absolute start-0 top-1/2 md:start-1 z-20 -translate-y-1/2"
      onKeyDown={(e) => {
        if (e.key === "Escape" && card != null) {
          e.stopPropagation();
          closeCard();
        }
      }}
    >
      <div
        ref={listRef}
        data-scrubbing={scrubbing || undefined}
        className="relative flex max-h-[min(70vh,40rem)] flex-col overflow-x-hidden overflow-y-auto overscroll-contain py-1 [scrollbar-width:none]"
        onPointerDown={(e) => {
          const at = e.button === 0 ? markAt(e.clientY) : null;
          if (at == null) return;
          scrub.current = { last: at, moved: false };
          clearTimeout(cardTimer.current);
          setCard(at);
        }}
        onPointerMove={(e) => {
          const s = scrub.current;
          if (!s) return;
          // A release outside the rail before the capture starts sends no pointerup here.
          if (e.buttons === 0) return endScrub();
          const at = markAt(e.clientY);
          if (at == null || at === s.last) return;
          if (!s.moved) e.currentTarget.setPointerCapture(e.pointerId);
          scrub.current = { last: at, moved: true };
          setScrubbing(true);
          setPointed(at);
          setCard(at);
          jump(items[at]!.index, "scrub");
        }}
        onPointerUp={endScrub}
        // Once the capture starts, the pointer does not leave; before it, a leave ends the press.
        onPointerLeave={() => {
          // A drag holds the pointer capture, so this fires only when the drag ends outside.
          endScrub();
          closeCard();
          setPointed(null);
        }}
        onPointerCancel={endScrub}
        onLostPointerCapture={endScrub}
      >
        {items.map((item, position) => {
          const isCurrent = current.has(item.index);
          const isPointed = pointed === position;
          const scale = REST + (1 - REST) * markProgress(position, pointed);
          const motionStyle = {
            transition: scrubbing || reduceMotion ? "none" : `transform 0.15s ${EASE_OUT}`,
          };
          return (
            <button
              key={item.index}
              type="button"
              data-rail-position={position}
              aria-current={isCurrent || undefined}
              aria-label={formatMsg("shared.agent.rail_jump", {
                position: count.format(position + 1),
              })}
              onPointerEnter={() => !scrub.current && point(position)}
              onFocus={(e) => {
                if (!e.currentTarget.matches(":focus-visible")) return;
                // Focus opens the card at once, as in Codex.
                clearTimeout(cardTimer.current);
                setPointed(position);
                setCard(position);
              }}
              onBlur={() => {
                setPointed((p) => (p === position ? null : p));
                setCard((c) => (c === position ? null : c));
              }}
              onClick={() => !swallowClick.current && jump(item.index, "click")}
              // The mark fills only the thread's own side padding, so it never takes a click on text.
              // `min-w-0!` undoes the 44px touch minimum of globals.css, which would cover the text.
              className="flex h-2.5 w-3 min-w-0! shrink-0 cursor-pointer items-center outline-none md:w-8"
            >
              <span
                aria-hidden
                className={cn(
                  "relative h-0.5 w-[30px] transition-[color,opacity] duration-[80ms] ease-out",
                  isPointed
                    ? "text-foreground opacity-100"
                    : isCurrent && pointed == null
                      ? "text-foreground opacity-60"
                      : "text-muted-foreground opacity-40",
                )}
              >
                <span
                  className="absolute inset-y-0 start-0 bg-current ltr:origin-left rtl:origin-right"
                  style={{ width: LINE, transform: `scaleX(${scale})`, ...motionStyle }}
                />
              </span>
            </button>
          );
        })}
      </div>
      {card != null && items[card] ? <RailCard item={items[card]!} top={cardTop} /> : null}
    </motion.nav>
  );
}

/** Codex's hover card: the start of the user message, and the first lines of its reply. */
function RailCard({ item, top }: { item: RailItem; top: number }) {
  const reply = replyPreview(item.reply);
  return (
    <div
      role="tooltip"
      style={{ top }}
      className="pointer-events-none absolute start-full ms-1 w-80 max-w-[calc(100vw-1rem)] -translate-y-1/2 rounded-xl border border-border/60 bg-popover p-2 text-sm text-popover-foreground shadow-lg"
    >
      {/* The card takes no pointer, so it cannot scroll: a very long message ends with an ellipsis. */}
      <p dir="auto" className="line-clamp-12 whitespace-pre-wrap break-words font-medium">
        {item.text}
      </p>
      {reply ? (
        <p dir="auto" className="mt-0.5 line-clamp-3 text-muted-foreground">
          {reply}
        </p>
      ) : null}
    </div>
  );
}
