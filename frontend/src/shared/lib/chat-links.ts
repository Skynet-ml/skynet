/**
 * The chats that a message links to. The feature that knows the chats of this computer registers
 * itself here, so shared chat code needs no import from it.
 */

export interface LinkedChat {
  title: string;
  activity: "idle" | "working" | "waiting";
  project: string;
  branch: string | null;
  model: string;
  pull: { number: number; title: string | null; state: "open" | "draft" | "closed" | "merged" } | null;
}

export interface ChatSource {
  find: (id: string) => LinkedChat | null;
  /** Look for a chat that `find` does not know. A result comes through `watch`. */
  want?: (id: string) => void;
  /** Calls back after each change of the chats. Call the result to stop. */
  watch: (changed: () => void) => () => void;
  open: (id: string) => void;
}

const sources = new Set<ChatSource>();
const waiting = new Set<() => void>();
const tell = () => waiting.forEach((changed) => changed());

/** Let a feature name and open linked chats. Returns a function that takes it out again. */
export function registerChatSource(source: ChatSource): () => void {
  sources.add(source);
  const stop = source.watch(tell);
  tell();
  return () => {
    sources.delete(source);
    stop();
    tell();
  };
}

/** Calls back when a linked chat can have another title or state. */
export function watchLinkedChats(changed: () => void): () => void {
  waiting.add(changed);
  return () => {
    waiting.delete(changed);
  };
}

export function findLinkedChat(id: string): LinkedChat | null {
  for (const source of sources) {
    const chat = source.find(id);
    if (chat) return chat;
  }
  return null;
}

/** Ask for the title of a linked chat that no source knows yet. */
export function wantLinkedChat(id: string): void {
  if (!findLinkedChat(id)) for (const source of sources) source.want?.(id);
}

export function openLinkedChat(id: string): void {
  [...sources].find((source) => source.find(id))?.open(id);
}

export interface ChatTarget {
  id: string;
  /** The link has the engine's own form, so no browser can open it. */
  native: boolean;
}

const decoded = (part: string) => {
  try {
    return decodeURIComponent(part);
  } catch {
    return null;
  }
};

/** The chat that a link names: a link of this app, or the engine's own `t3-thread:` link. */
export function linkedChat(href: string): ChatTarget | null {
  const native = /^t3-thread:\/\/(?:v1|v2\/[^/?#]+)\/([^/?#]+)$/.exec(href);
  if (native) {
    const id = decoded(native[1]!);
    return id ? { id, native: true } : null;
  }
  const own = typeof window === "undefined" ? "" : window.location.origin;
  const path = own && href.startsWith(`${own}/`) ? href.slice(own.length) : href;
  if (!path.startsWith("/chat?")) return null;
  const id = new URLSearchParams(path.slice("/chat?".length).split("#")[0]).get("chat");
  return id ? { id, native: false } : null;
}
