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

/** What the engine tells of a chat's place. */
export interface EnginePlace {
  id: string;
  pinned: boolean;
  /** Sorts as plain text. Null, or none from an older engine: the chat has no place in the engine's order. */
  orderKey?: string | null;
}

/**
 * Put the engine's order of its chats into the stored order, which also holds the other chats.
 *
 * Args:
 *   stored: The stored chat ids, first to last.
 *   places: The engine's chats. Pinned chats and the others have separate orders.
 *
 * Returns:
 *   The order to show. The engine's chats take the places that they hold together, in the
 *   engine's order. A chat of the engine that the stored order does not hold goes first.
 */
export function withEngineOrder(
  stored: readonly string[],
  places: readonly EnginePlace[],
): string[] {
  let order: string[] = [...stored];
  for (const pinned of [false, true]) {
    const keys = new Map(
      places
        .filter((chat) => chat.pinned === pinned && typeof chat.orderKey === "string")
        .map((chat) => [chat.id, chat.orderKey!]),
    );
    const sorted = [...keys.keys()].sort((a, b) =>
      keys.get(a)! < keys.get(b)! ? -1 : keys.get(a)! > keys.get(b)! ? 1 : 0,
    );
    order = reorderChatIds(order, sorted, sorted);
  }
  return order;
}

/** One move of the user. */
export interface ChatMove {
  /** The whole order after the move. */
  ids: readonly string[];
  /** The chats that moved. */
  moved: readonly string[];
}

/**
 * Put one move into an order that can have newer moves of other chats.
 *
 * Args:
 *   order: The order to change.
 *   move: The move. Only the places of its moved chats, and of chats that `order` does not hold, count.
 *
 * Returns:
 *   The order with each of these chats after the nearest chat that is before it in the move.
 */
export function withMove(order: readonly string[], { ids, moved }: ChatMove): readonly string[] {
  const moving = new Set([...moved, ...ids.filter((id) => !order.includes(id))]);
  const next = order.filter((id) => !moving.has(id));
  ids.forEach((id, index) => {
    if (!moving.has(id)) return;
    const neighbour = ids.slice(0, index).findLast((other) => next.includes(other));
    next.splice(neighbour === undefined ? 0 : next.indexOf(neighbour) + 1, 0, id);
  });
  return next;
}
