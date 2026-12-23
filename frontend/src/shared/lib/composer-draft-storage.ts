/**
 * The browser records of the composer drafts. A sign-out deletes them, so
 * this part stays apart from the chat panel that reads and writes them.
 */

export type DraftStorage = Pick<Storage, "getItem" | "setItem" | "removeItem" | "key" | "length">;

export const DRAFT_KEY_PREFIX = "skynet:composer-draft:";

/** Tells the open panel that a sign-out cleared every draft. */
export const DRAFTS_CLEARED_EVENT = "composer-draft:cleared";

/** The browser's storage, or null when it is blocked. */
export function draftStorage(): DraftStorage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** Clear every draft on a sign-out, in the storage and in the open panel: the Mac app's page stays. */
export function clearAllDrafts(): void {
  clearStoredDrafts(() => true);
  if (typeof window !== "undefined") window.dispatchEvent(new Event(DRAFTS_CLEARED_EVENT));
}

/** Delete the stored drafts whose key matches. */
export function clearStoredDrafts(
  match: (key: string) => boolean,
  storage: DraftStorage | null = draftStorage(),
): void {
  if (!storage) return;
  try {
    const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i));
    for (const key of keys)
      if (key?.startsWith(DRAFT_KEY_PREFIX) && match(key)) storage.removeItem(key);
  } catch {
    // Blocked storage holds no draft.
  }
}
