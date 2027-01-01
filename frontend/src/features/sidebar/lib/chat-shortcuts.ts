import type { KeyCommand } from "@/shared/lib/key-rules";

/** The keys that work on the chat list from any place in the app. */
export type ChatShortcut =
  | { type: "new" }
  | { type: "toggle-sidebar" }
  | { type: "step"; by: 1 | -1 }
  | { type: "jump"; index: number }
  | { type: "pin" }
  | { type: "unread" }
  | { type: "pop-out" }
  | { type: "regenerate-title" }
  | { type: "editor" }
  | { type: "new-local" }
  | { type: "copy-link" }
  | { type: "done" }
  | { type: "undo" };

type ShortcutKeys = Pick<
  KeyboardEvent,
  "key" | "code" | "shiftKey" | "altKey" | "ctrlKey" | "metaKey"
>;

/**
 * The chat shortcut of a key press, or null. The browser owns Cmd/Ctrl+1-9 for its tabs, so the
 * jump works only in the desktop app. A Hebrew layout gives its own letter in `key`, so a key
 * that is not Latin counts by its place on the keyboard. On a Mac, Ctrl+B and Ctrl+N move the
 * text cursor, so only Cmd counts there.
 */
export function chatShortcut(event: ShortcutKeys, desktop: boolean, mac: boolean): ChatShortcut | null {
  if (event.altKey || event.metaKey !== mac || event.ctrlKey === mac) return null;
  const letter = /^[a-z]$/i.test(event.key)
    ? event.key.toLowerCase()
    : (/^Key([A-Z])$/.exec(event.code)?.[1]?.toLowerCase() ?? null);
  if (event.shiftKey) {
    if (event.code === "BracketLeft") return { type: "step", by: -1 };
    if (event.code === "BracketRight") return { type: "step", by: 1 };
    if (letter === "o") return { type: "new" };
    if (letter === "p") return { type: "pin" };
    if (letter === "u") return { type: "unread" };
    return null;
  }
  const digit = /^Digit([1-9])$/.exec(event.code)?.[1];
  if (digit && desktop) return { type: "jump", index: Number(digit) - 1 };
  if (letter === "n") return { type: "new" };
  if (letter === "b") return { type: "toggle-sidebar" };
  return null;
}

const COMMANDS: Partial<Record<KeyCommand, ChatShortcut>> = {
  "chat.new": { type: "new" },
  "sidebar.toggle": { type: "toggle-sidebar" },
  "thread.previous": { type: "step", by: -1 },
  "thread.next": { type: "step", by: 1 },
  "thread.pin": { type: "pin" },
  "thread.toggleRead": { type: "unread" },
  "thread.popout": { type: "pop-out" },
  "thread.regenerateTitle": { type: "regenerate-title" },
  "editor.openFavorite": { type: "editor" },
  "chat.newLocal": { type: "new-local" },
  "chat.newWithoutProject": { type: "new" },
  "thread.copyReference": { type: "copy-link" },
  "thread.settle": { type: "done" },
  "thread.undo": { type: "undo" },
};

/** The chat shortcut of a command of the user's own keys, or null for a command of another place. */
export function commandShortcut(command: KeyCommand | null): ChatShortcut | null {
  if (!command) return null;
  const digit = /^thread\.jump\.([1-9])$/.exec(command)?.[1];
  return digit ? { type: "jump", index: Number(digit) - 1 } : (COMMANDS[command] ?? null);
}

/** The chat `by` places from the open one in the shown order. With no open chat, the list starts at its end. */
export function steppedChat(
  ids: readonly string[],
  activeId: string | null,
  by: 1 | -1,
): string | null {
  const at = activeId === null ? -1 : ids.indexOf(activeId);
  if (at < 0) return (by === 1 ? ids[0] : ids.at(-1)) ?? null;
  return ids[at + by] ?? null;
}

/** How many chats the recent-chat switcher lists. */
export const RECENT_CHAT_LIMIT = 10;

/**
 * The chats of the switcher: the ones this window opened, the latest first, then the ones with the
 * latest change.
 */
export function recentChats<T extends { id: string; updatedAt?: string | null }>(
  visits: readonly string[],
  chats: readonly T[],
): T[] {
  const byId = new Map(chats.map((chat) => [chat.id, chat]));
  const opened = visits.flatMap((id) => byId.get(id) ?? []);
  const seen = new Set(visits);
  const time = (chat: T) => new Date(chat.updatedAt ?? 0).getTime() || 0;
  const rest = chats.filter((chat) => !seen.has(chat.id)).sort((a, b) => time(b) - time(a));
  return [...opened, ...rest].slice(0, RECENT_CHAT_LIMIT);
}
