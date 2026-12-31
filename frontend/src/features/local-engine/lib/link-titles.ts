/** The titles of linked chats that the engine's list does not have. */
import { engineHasChats, knownEngineChat } from "./chats";
import { engineCall } from "./client";

export interface LinkTitle {
  chatId: string;
  title: string;
  /** Empty when the chat has no project. */
  folder: string;
}

const found = new Map<string, LinkTitle>();
/** Chats that the engine was asked about, so each one costs one question. */
const asked = new Set<string>();
const listeners = new Set<() => void>();
let next: string[] = [];

async function askEngine(): Promise<void> {
  const ids = next;
  next = [];
  try {
    const links = await engineCall<readonly LinkTitle[]>("threads", "linkTitles", ids);
    for (const link of links) found.set(link.chatId, link);
    if (links.length > 0) for (const listener of [...listeners]) listener();
  } catch {
    // The link keeps its written words, and can ask again.
    for (const id of ids) asked.delete(id);
  }
}

export function linkTitle(id: string): LinkTitle | undefined {
  return found.get(id);
}

/** Asks the engine for the title of a linked chat that its list does not have. */
export function wantLinkTitle(id: string): void {
  // The engine refuses the whole question for one id with spaces around it.
  if (asked.has(id) || id !== id.trim() || knownEngineChat(id) || !engineHasChats()) return;
  asked.add(id);
  // One question for all links that show at the same time.
  if (next.push(id) === 1) queueMicrotask(() => void askEngine());
}

/** Calls back after new titles. Call the result to stop. */
export function onLinkTitles(changed: () => void): () => void {
  listeners.add(changed);
  return () => {
    listeners.delete(changed);
  };
}
