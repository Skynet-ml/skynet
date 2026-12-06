// The chat pane's saved tabs (SKY-1150): the conversation GET and PATCH carry
// `pane_tabs` (SKY-1148). The panel's own conversation load and the pane's saves
// note them here, so a chat switch reads no second copy of the history. A save
// that has not answered shows at once; a failed one falls back to what the server holds.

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

// Each chat's saves, kept outside the store because no reader renders them.
interface ChatSaves {
  /** The last tabs the server held: from a load or a saved PATCH. */
  confirmed: { value: unknown } | null;
  /** The number of the last save that `confirmed` covers. A load covers every save up to `last`. */
  confirmedSeq: number;
  /** The number of the last save that started. */
  last: number;
  /** The tabs of each save that has not answered, by its number. */
  running: Map<number, unknown>;
}
const saves = new Map<string, ChatSaves>();

/**
 * Get a chat's save record, and make one if it has none.
 *
 * Args:
 *   chatKey: The chat's source key.
 *
 * Returns:
 *   The chat's save record.
 */
function savesOf(chatKey: string): ChatSaves {
  let chat = saves.get(chatKey);
  if (!chat) {
    chat = { confirmed: null, confirmedSeq: 0, last: 0, running: new Map() };
    saves.set(chatKey, chat);
  }
  return chat;
}

/**
 * Set or remove a chat's entry in the store.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   entry: The raw `pane_tabs` value, or null to remove the entry.
 */
function setEntry(chatKey: string, entry: { value: unknown } | null): void {
  if (entry === null) {
    if (!store.tabs.has(chatKey)) return;
    const tabs = new Map(store.tabs);
    tabs.delete(chatKey);
    setStore({ ...store, tabs });
    return;
  }
  // A reload of the same tabs keeps the old entry, so the pane restores nothing again.
  if (
    store.tabs.has(chatKey) &&
    JSON.stringify(store.tabs.get(chatKey)) === JSON.stringify(entry.value)
  )
    return;
  setStore({ ...store, tabs: new Map(store.tabs).set(chatKey, entry.value) });
}

/** The state of a chat's saves when a load starts; see `paneTabsLoadMark`. */
export interface PaneTabsLoadMark {
  /** The number of the last save that had started. */
  last: number;
  /** Whether a save was running. */
  running: boolean;
}

/**
 * Mark a chat's saves when a load starts, so the load's answer can tell if it is stale.
 *
 * Args:
 *   chatKey: The chat's source key.
 *
 * Returns:
 *   The mark to pass to `notePaneTabs` with the load's answer.
 */
export function paneTabsLoadMark(chatKey: string): PaneTabsLoadMark {
  const chat = savesOf(chatKey);
  return { last: chat.last, running: chat.running.size > 0 };
}

/**
 * Note a chat's saved pane tabs from a conversation load.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The raw `pane_tabs` value.
 *   mark: The mark that `paneTabsLoadMark` took when the load started.
 */
export function notePaneTabs(chatKey: string, paneTabs: unknown, mark: PaneTabsLoadMark): void {
  const chat = savesOf(chatKey);
  // A save that ran during the read can commit before or after it, so the read may be
  // older than that save. Only a read with no save around it shows what the server holds.
  if (mark.running || chat.last !== mark.last || chat.running.size > 0) return;
  chat.confirmed = { value: paneTabs };
  chat.confirmedSeq = chat.last;
  setEntry(chatKey, chat.confirmed);
}

/**
 * Note the tabs of a save that starts now, so a return to the chat restores them.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The raw `pane_tabs` value that the save sends.
 *
 * Returns:
 *   A function to call with the save's result. A saved PATCH becomes the confirmed
 *   tabs. The entry then shows the newest save that has not answered, or else the
 *   confirmed tabs, so a failed save never leaves tabs that the server did not hold.
 */
export function beginPaneTabsSave(chatKey: string, paneTabs: unknown): (ok: boolean) => void {
  const chat = savesOf(chatKey);
  const seq = ++chat.last;
  chat.running.set(seq, paneTabs);
  setEntry(chatKey, { value: paneTabs });
  return (ok) => {
    chat.running.delete(seq);
    if (ok && seq > chat.confirmedSeq) {
      chat.confirmed = { value: paneTabs };
      chat.confirmedSeq = seq;
    }
    const newer = [...chat.running.keys()].filter((n) => n > chat.confirmedSeq);
    if (newer.length > 0) setEntry(chatKey, { value: chat.running.get(Math.max(...newer)) });
    else setEntry(chatKey, chat.confirmed);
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
  const chat = savesOf(chatKey);
  if (!chat.confirmed) chat.confirmed = { value: undefined };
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
