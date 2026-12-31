"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { isMac } from "@/shared/hooks/use-is-mac";
import { pressesCommand } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowDown, ArrowUp, MagnifyingGlass, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SEARCH_BAR_CLASS } from "@/shared/ui/search-input";

import { findRanges, showRange, stepIndex } from "./chat-find";
import { scrollPane } from "./collapsible-message";
import { THREAD_JUMP_EVENT } from "./scroll-position";

const TYPE_MS = 150;
// Longer than a fold's motion, after which a match has its last position.
const SETTLE_MS = 350;
const ALL = "chat-find";
const CURRENT = "chat-find-current";
const PAINT = `::highlight(${ALL}) { background-color: rgba(160, 120, 70, 0.28); }
::highlight(${CURRENT}) { background-color: rgba(160, 120, 70, 0.7); }`;
// The rows of folded work that hold the query: a group's header, then a step's own result.
const FOLDED = `[data-find-group] > div > button[aria-expanded="false"],
[data-find-step] button[aria-expanded="false"]:not([aria-haspopup])`;

function paint(name: string, ranges: Range[]) {
  if (typeof Highlight === "undefined" || !CSS.highlights) return;
  if (ranges.length) CSS.highlights.set(name, new Highlight(...ranges));
  else CSS.highlights.delete(name);
}

/** Cmd+F (Ctrl+F) over the chat drawn around `marker`. */
export function ChatFind({
  marker,
  onQuery,
}: {
  marker: React.RefObject<HTMLElement | null>;
  /** Gets the text to look for, so that folded work that holds it can open. */
  onQuery: (query: string) => void;
}) {
  const [at, setAt] = React.useState<{ chat: HTMLElement; box: HTMLElement } | null>(null);
  const [opened, setOpened] = React.useState(0);
  const before = React.useRef<Element | null>(null);

  React.useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const fixed =
        !event.altKey &&
        !event.shiftKey &&
        (event.code === "KeyF" || event.key.toLowerCase() === "f") &&
        (isMac() ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey) &&
        !(event.target instanceof Element && event.target.closest(".xterm"));
      if (!pressesCommand(event, "chat.find", fixed)) return;
      const chat = marker.current?.parentElement;
      // A chat that is out of view, or behind a dialog, leaves the keys to the browser.
      if (!chat?.getClientRects().length || chat.closest("[aria-hidden=true], [inert]")) return;
      const pane = scrollPane(chat);
      if (!pane?.parentElement) return;
      event.preventDefault();
      if (!pane.parentElement.contains(document.activeElement?.closest("[role=search]") ?? null))
        before.current = document.activeElement;
      setAt({ chat, box: pane });
      setOpened((n) => n + 1);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [marker]);

  const close = () => {
    setAt(null);
    onQuery("");
    if (before.current instanceof HTMLElement) before.current.focus({ preventScroll: true });
  };
  return at?.box.parentElement
    ? createPortal(
        <FindBar {...at} opened={opened} onQuery={onQuery} onClose={close} />,
        at.box.parentElement,
      )
    : null;
}

function FindBar({
  chat,
  box,
  opened,
  onQuery,
  onClose,
}: {
  chat: HTMLElement;
  box: HTMLElement;
  /** Grows each time the user presses the keys. */
  opened: number;
  onQuery: (query: string) => void;
  onClose: () => void;
}) {
  const [typed, setTyped] = React.useState("");
  const [query, setQuery] = React.useState("");
  const [place, setPlace] = React.useState({ index: -1, total: 0 });
  const input = React.useRef<HTMLInputElement>(null);
  const found = React.useRef<Range[]>([]);
  const current = React.useRef<Range | null>(null);
  const settle = React.useRef<ReturnType<typeof setTimeout>>(undefined);
  /** The rows this bar opened; closing it folds them again. */
  const unfolded = React.useRef(new Set<HTMLElement>());

  React.useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, [opened]);

  React.useEffect(() => {
    const id = setTimeout(() => setQuery(typed), TYPE_MS);
    return () => clearTimeout(id);
  }, [typed]);

  const choose = React.useCallback(
    (index: number, scroll: boolean) => {
      const range = found.current[index] ?? null;
      current.current = range;
      paint(CURRENT, range ? [range] : []);
      setPlace({ index, total: found.current.length });
      if (!range || !scroll) return;
      const show = () => {
        box.dispatchEvent(new Event(THREAD_JUMP_EVENT));
        showRange(range, box);
      };
      show();
      clearTimeout(settle.current);
      settle.current = setTimeout(show, SETTLE_MS);
    },
    [box],
  );

  React.useEffect(() => {
    current.current = null;
    clearTimeout(settle.current);
    onQuery(query);
    const rows = unfolded.current;
    const scan = () => {
      for (const row of query ? chat.querySelectorAll<HTMLElement>(FOLDED) : [])
        if (!rows.has(row)) {
          rows.add(row);
          row.click();
        }
      const ranges = findRanges(chat, query);
      found.current = ranges;
      paint(ALL, ranges);
      const last = current.current;
      if (last?.startContainer.isConnected) {
        const same = ranges.findIndex(
          (r) => r.startContainer === last.startContainer && r.startOffset === last.startOffset,
        );
        if (same >= 0) return choose(same, false);
      }
      // A new query starts from what the reader sees now.
      const top = box.getBoundingClientRect().top;
      const next = ranges.findIndex((r) => r.getBoundingClientRect().bottom >= top);
      choose(next < 0 ? ranges.length - 1 : next, !last);
    };
    scan();
    if (!query) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Folded work that opens, and a reply that streams, bring new text.
    const observer = new MutationObserver(() => {
      timer ??= setTimeout(() => {
        timer = undefined;
        scan();
      }, 100);
    });
    observer.observe(chat, {
      childList: true,
      characterData: true,
      subtree: true,
      attributeFilter: ["data-find-group", "data-find-step"],
    });
    return () => {
      observer.disconnect();
      clearTimeout(timer);
    };
  }, [query, chat, box, onQuery, choose]);

  React.useEffect(() => {
    const rows = unfolded.current;
    return () => {
      clearTimeout(settle.current);
      paint(ALL, []);
      paint(CURRENT, []);
      for (const row of rows)
        if (row.isConnected && row.getAttribute("aria-expanded") === "true") row.click();
      rows.clear();
    };
  }, []);

  const step = (by: number) => {
    // Enter before the pause ends looks for the new text at once.
    if (typed !== query) setQuery(typed);
    else if (found.current.length)
      choose(stepIndex(place.index, by, found.current.length), true);
  };
  const none = query.trim() !== "" && place.total === 0;

  return (
    <div
      role="search"
      className="absolute end-3 top-2 z-20 flex max-w-[calc(100%-1.5rem)] items-center gap-0.5 border border-border bg-background p-1 text-xs shadow-sm motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-150"
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return;
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          onClose();
        } else if (event.key === "Enter" && event.target === input.current) {
          event.preventDefault();
          step(event.shiftKey ? -1 : 1);
        }
      }}
    >
      <style>{PAINT}</style>
      <div className={cn("relative flex min-w-0 items-center focus-within:border-ring", SEARCH_BAR_CLASS)}>
        <MagnifyingGlass
          className="pointer-events-none absolute start-2 size-3.5 text-muted-foreground"
          aria-hidden="true"
        />
        <input
          ref={input}
          type="text"
          dir="auto"
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
          placeholder={msg("shared.code_editor.find.placeholder")}
          aria-label={msg("shared.code_editor.find.placeholder")}
          spellCheck={false}
          autoComplete="off"
          className="h-7 w-44 min-w-0 bg-transparent ps-7 pe-2 text-foreground outline-none placeholder:text-muted-foreground"
        />
      </div>
      <span
        role="status"
        className="min-w-16 shrink-0 px-1.5 text-center tabular-nums text-muted-foreground"
      >
        {none
          ? msg("shared.code_editor.find.no_results")
          : place.total > 0 &&
            formatMsg("shared.code_editor.find.count", {
              current: place.index + 1,
              total: place.total,
            })}
      </span>
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={msg("shared.code_editor.find.previous")}
        disabled={!place.total}
        onClick={() => step(-1)}
      >
        <ArrowUp aria-hidden="true" />
      </Button>
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={msg("shared.code_editor.find.next")}
        disabled={!place.total}
        onClick={() => step(1)}
      >
        <ArrowDown aria-hidden="true" />
      </Button>
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={msg("shared.code_editor.find.close")}
        onClick={onClose}
      >
        <X aria-hidden="true" />
      </Button>
    </div>
  );
}
