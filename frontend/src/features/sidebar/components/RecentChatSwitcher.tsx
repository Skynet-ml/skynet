"use client";

import * as React from "react";

import { pressesCommand } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { recentChats } from "../lib/chat-shortcuts";

type Chat = { id: string; title: string; updatedAt?: string | null };

/** A quick press switches with no flash of the list. */
const SHOW_AFTER_MS = 150;

/**
 * The recent chats: Ctrl+Tab in the desktop app, or the user's own keys, go to the chat before this
 * one. While Ctrl is held, the keys move through the list, and the release opens the marked chat.
 * Escape closes the list. Keys without Ctrl have no such release, so they switch at once.
 *
 * Args:
 *   chats: The chats of the list.
 *   activeId: The open chat, or null.
 *   onPick: Opens a chat.
 */
export function RecentChatSwitcher({
  chats,
  activeId,
  onPick,
}: {
  chats: readonly Chat[];
  activeId: string | null;
  onPick: (id: string) => void;
}) {
  const visits = React.useRef<readonly string[]>([]);
  React.useEffect(() => {
    if (activeId) visits.current = [activeId, ...visits.current.filter((id) => id !== activeId)];
  }, [activeId]);

  const [open, setOpen] = React.useState<{ rows: Chat[]; index: number } | null>(null);
  const [shown, setShown] = React.useState(false);
  const isOpen = open !== null;
  React.useEffect(() => {
    if (!isOpen) return;
    const timer = setTimeout(() => setShown(true), SHOW_AFTER_MS);
    return () => {
      clearTimeout(timer);
      setShown(false);
    };
  }, [isOpen]);

  const choose = (chat: Chat | undefined) => {
    setOpen(null);
    if (chat && chat.id !== activeId) onPick(chat.id);
  };
  const onKeyDown = React.useEffectEvent((event: KeyboardEvent) => {
    // A browser owns Ctrl+Tab for its tabs.
    const tab =
      Boolean(window.skynetDesktop) &&
      event.key === "Tab" &&
      event.ctrlKey &&
      !event.metaKey &&
      !event.altKey;
    const back = pressesCommand(event, "thread.recent.previous", tab && event.shiftKey);
    const moves = back || pressesCommand(event, "thread.recent.next", tab && !event.shiftKey);
    if (open && event.key === "Escape") setOpen(null);
    else if (open && event.key === "Enter") choose(open.rows[open.index]);
    else if (moves && open) {
      const count = open.rows.length;
      setOpen({ ...open, index: (open.index + (back ? count - 1 : 1)) % count });
      setShown(true);
    } else if (moves && !event.repeat) {
      const rows = recentChats(visits.current, chats);
      // The open chat is the first row, so the first press marks the one before it.
      const first = rows[0]?.id === activeId ? 1 : 0;
      const index = back ? rows.length - 1 : first;
      if (rows.length > first) {
        if (event.ctrlKey) setOpen({ rows, index });
        else choose(rows[index]);
      }
    } else return;
    event.preventDefault();
    event.stopPropagation();
  });
  const onKeyUp = React.useEffectEvent((event: KeyboardEvent) => {
    if (open && event.key === "Control") choose(open.rows[open.index]);
  });
  React.useEffect(() => {
    const down = (event: KeyboardEvent) => onKeyDown(event);
    const up = (event: KeyboardEvent) => onKeyUp(event);
    // The release of Ctrl over another window never comes here.
    const leave = () => setOpen(null);
    window.addEventListener("keydown", down, true);
    window.addEventListener("keyup", up, true);
    window.addEventListener("blur", leave);
    return () => {
      window.removeEventListener("keydown", down, true);
      window.removeEventListener("keyup", up, true);
      window.removeEventListener("blur", leave);
    };
  }, []);

  if (!open || !shown) return null;
  return (
    <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center p-4">
      <ul
        role="listbox"
        aria-label={msg("sidebar.chats.recent")}
        className="pointer-events-auto w-full max-w-md border border-border bg-popover p-1 text-sm text-popover-foreground shadow-lg"
      >
        {open.rows.map((chat, index) => (
          <li
            key={chat.id}
            role="option"
            aria-selected={index === open.index}
            onClick={() => choose(chat)}
            className={cn(
              "cursor-pointer truncate px-2.5 py-1.5 text-start",
              index === open.index && "bg-accent text-accent-foreground",
            )}
          >
            <bdi>{chat.title}</bdi>
          </li>
        ))}
      </ul>
      <span role="status" className="sr-only">
        {open.rows[open.index]?.title}
      </span>
    </div>
  );
}
