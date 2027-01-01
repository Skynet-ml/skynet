/**
 * Read a stored list of ids, such as the manual order of the chats or of the groups.
 *
 * Args:
 *   storageKey: The list's storage key.
 *
 * Returns:
 *   The stored ids, or an empty list when none is stored or it is not valid.
 */
export function readIdList(storageKey: string): string[] {
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(raw) ? raw.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

/**
 * Store a list of ids.
 *
 * Args:
 *   storageKey: The list's storage key.
 *   ids: The ids to store.
 */
export function writeIdList(storageKey: string, ids: readonly string[]): void {
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(ids));
  } catch {
    // A full or blocked storage keeps the list for this visit only.
  }
}
