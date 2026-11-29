/**
 * The manual order of the sidebar's chats, as the Codex chat list keeps it:
 * one stored list of chat ids. A chat the list does not hold shows first.
 * This file is import-free so node:test can load it.
 */

/**
 * Put the rows in the stored manual order.
 *
 * Args:
 *   rows: The rows to order. Rows the stored order does not hold keep their order here.
 *   stored: The stored chat ids, first to last.
 *
 * Returns:
 *   The rows the stored order does not hold, then the others in the stored order.
 */
export function applyChatOrder<T extends { id: string }>(
  rows: readonly T[],
  stored: readonly string[],
): T[] {
  const rank = new Map(stored.map((id, index) => [id, index]));
  const fresh = rows.filter((row) => !rank.has(row.id));
  const known = rows
    .filter((row) => rank.has(row.id))
    .sort((a, b) => rank.get(a.id)! - rank.get(b.id)!);
  return [...fresh, ...known];
}

/**
 * Make the stored order after the user moves a row.
 *
 * Args:
 *   stored: The stored chat ids before the move.
 *   shownIds: The ids of all rows on view before the move, in the order on view.
 *   movedIds: Some or all of the ids on view, in their new order.
 *
 * Returns:
 *   The new stored order. The moved ids take the places they held together, in the new
 *   order. A stored id that is not on view (a chat not loaded, or filtered out) keeps its place.
 */
export function reorderChatIds(
  stored: readonly string[],
  shownIds: readonly string[],
  movedIds: readonly string[],
): string[] {
  const known = new Set(stored);
  const base = [...new Set(shownIds.filter((id) => !known.has(id))), ...new Set(stored)];
  const moved = new Set(movedIds);
  const queue = movedIds.filter((id) => base.includes(id));
  let next = 0;
  return base.map((id) => (moved.has(id) ? queue[next++]! : id));
}
