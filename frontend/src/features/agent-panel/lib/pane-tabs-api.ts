// The chat pane's saved tabs (SKY-1150): the conversation GET and PATCH carry
// `pane_tabs` (SKY-1148). The panel's own conversation load and the pane's save
// note them here, so a chat switch reads no second copy of the history.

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
 * Note the tabs of a save that has not finished, so a return to the chat restores them.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The raw `pane_tabs` value that the save sends.
 *
 * Returns:
 *   A function that puts the chat's entry from before back, for a failed save. It
 *   does nothing when a later load or save replaced the entry.
 */
export function notePendingPaneTabs(chatKey: string, paneTabs: unknown): () => void {
  const known = store.tabs.has(chatKey);
  const before = store.tabs.get(chatKey);
  notePaneTabs(chatKey, paneTabs);
  const noted = store.tabs.get(chatKey);
  return () => {
    if (store.tabs.get(chatKey) !== noted) return;
    const tabs = new Map(store.tabs);
    if (known) tabs.set(chatKey, before);
    else tabs.delete(chatKey);
    setStore({ ...store, tabs });
  };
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
 * Clear the adoption once the pane used it, so a later pick of that chat starts clean.
 */
export function takeAdopted(): void {
  if (store.adopted !== null) setStore({ ...store, adopted: null });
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
