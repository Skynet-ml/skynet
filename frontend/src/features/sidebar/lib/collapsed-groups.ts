/**
 * The repository and folder groups the user closed in a sidebar list. The
 * browser keeps them between visits, one stored list of group keys per list.
 * This file is import-free so node:test can load it.
 */

export const RUN_GROUPS_COLLAPSED_KEY = "app.sidebar.groups.collapsed";
export const CHAT_GROUPS_COLLAPSED_KEY = "app.sidebar.chats.groups.collapsed";

/**
 * Rebuild the closed group keys from stored JSON.
 *
 * Args:
 *   raw: The stored value, or null when none is stored.
 *
 * Returns:
 *   The stored keys; an empty set when the value is missing or not valid.
 */
export function parseCollapsedGroups(raw: string | null): ReadonlySet<string> {
  try {
    const parsed: unknown = JSON.parse(raw ?? "[]");
    return new Set(
      Array.isArray(parsed) ? parsed.filter((key): key is string => typeof key === "string") : [],
    );
  } catch {
    return new Set();
  }
}

/**
 * Read the closed group keys of one list.
 *
 * Args:
 *   storageKey: The list's storage key.
 *
 * Returns:
 *   The stored keys; an empty set when storage is blocked.
 */
export function readCollapsedGroups(storageKey: string): ReadonlySet<string> {
  try {
    return parseCollapsedGroups(window.localStorage.getItem(storageKey));
  } catch {
    return new Set();
  }
}

/**
 * Open a closed group or close an open one, and store the result.
 *
 * Args:
 *   storageKey: The list's storage key.
 *   current: The closed group keys now.
 *   key: The group to toggle.
 *
 * Returns:
 *   The new closed group keys.
 */
export function toggleCollapsedGroup(
  storageKey: string,
  current: ReadonlySet<string>,
  key: string,
): ReadonlySet<string> {
  const next = new Set(current);
  if (!next.delete(key)) next.add(key);
  return writeCollapsedGroups(storageKey, next);
}

/**
 * Store a new set of closed groups, for Collapse all, Expand all and Collapse others.
 *
 * Args:
 *   storageKey: The list's storage key.
 *   keys: The group keys to keep closed.
 *
 * Returns:
 *   The closed group keys.
 */
export function writeCollapsedGroups(
  storageKey: string,
  keys: Iterable<string>,
): ReadonlySet<string> {
  const next = new Set(keys);
  try {
    window.localStorage.setItem(storageKey, JSON.stringify([...next]));
  } catch {
    // A full or blocked storage keeps the groups for this visit only.
  }
  return next;
}
