/**
 * The browser records of the composer drafts. A sign-out deletes them, so
 * this part stays apart from the chat panel that reads and writes them.
 */

export type DraftStorage = Pick<Storage, "getItem" | "setItem" | "removeItem" | "key" | "length">;

export const DRAFT_KEY_PREFIX = "skynet:composer-draft:";

/** The browser's storage, or null when it is blocked. */
export function draftStorage(): DraftStorage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** Delete the stored drafts whose key matches; every account's when `match` is left out. */
export function clearStoredDrafts(
  match: (key: string) => boolean = () => true,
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
