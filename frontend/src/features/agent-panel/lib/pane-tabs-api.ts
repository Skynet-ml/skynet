// The chat pane's saved tabs (SKY-1150): the conversation GET and PATCH carry
// `pane_tabs` (SKY-1148). The panel's own conversation load notes them here, so
// a chat switch reads no second copy of the history. The save is best effort,
// like the rest of the conversation client: a failure keeps the tabs on screen.

import { apiUrl, fetchWithAuthRetry, hostedRunsAvailable } from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

/** The URL of one conversation, on the source its key names. */
function conversationUrl(chatKey: string): string {
  const { source, id } = parseSourceKey(chatKey);
  const path = `/agent/conversations/${encodeURIComponent(id)}`;
  return source === "hosted" ? apiUrl(path, "hosted") : `${getRuntimeEnv().apiUrl}${path}`;
}

// An unlinked Mac would send a web id to the local backend.
const reachable = (chatKey: string) =>
  parseSourceKey(chatKey).source !== "hosted" || hostedRunsAvailable();

/** The saved tabs that each chat's load or save noted, and the last blank chat the server named. */
export interface PaneTabsStore {
  /** Each chat's raw `pane_tabs`, by source key; a chat with none maps to undefined. */
  tabs: ReadonlyMap<string, unknown>;
  /** The chat that a new, blank chat became on its first turn. */
  adopted: string | null;
}

let store: PaneTabsStore = { tabs: new Map(), adopted: null };
const listeners = new Set<() => void>();

/**
 * Replace the store and tell its readers.
 *
 * Args:
 *   next: The new store.
 */
function setStore(next: PaneTabsStore): void {
  store = next;
  for (const listener of listeners) listener();
}

/**
 * Note a chat's saved pane tabs from a load or a save.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The raw `pane_tabs` value.
 */
export function notePaneTabs(chatKey: string, paneTabs: unknown): void {
  // A reload of the same tabs keeps the old entry, so the pane restores nothing again.
  if (
    store.tabs.has(chatKey) &&
    JSON.stringify(store.tabs.get(chatKey)) === JSON.stringify(paneTabs)
  )
    return;
  setStore({ ...store, tabs: new Map(store.tabs).set(chatKey, paneTabs) });
}

/**
 * Note that a new, blank chat became `chatKey` on its first turn, so its pane keeps its tabs.
 *
 * Args:
 *   chatKey: The new chat's source key.
 */
export function adoptPaneTabs(chatKey: string): void {
  // The server made the chat just now, so it has no saved tabs.
  const tabs = store.tabs.has(chatKey) ? store.tabs : new Map(store.tabs).set(chatKey, undefined);
  setStore({ tabs, adopted: chatKey });
}

/**
 * Call `listener` after each change to the noted pane tabs; for `useSyncExternalStore`.
 *
 * Args:
 *   listener: Called after each change.
 *
 * Returns:
 *   A function that stops the calls.
 */
export function subscribePaneTabs(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * Read the noted pane tabs.
 *
 * Returns:
 *   The store; a new object after each change.
 */
export function readPaneTabs(): PaneTabsStore {
  return store;
}

/**
 * Save a chat's pane tabs.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The tabs in their saved shape.
 *
 * Returns:
 *   True when the server saved them.
 */
export async function savePaneTabs(chatKey: string, paneTabs: unknown): Promise<boolean> {
  if (!reachable(chatKey)) return false;
  // A return to the chat before the answer restores the tabs it left.
  notePaneTabs(chatKey, paneTabs);
  try {
    const res = await fetchWithAuthRetry(conversationUrl(chatKey), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pane_tabs: paneTabs }),
    });
    return res.ok;
  } catch {
    return false;
  }
}
