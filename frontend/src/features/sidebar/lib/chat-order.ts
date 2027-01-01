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

/**
 * Find the ids that a move put in another place: the fewest ids that explain the new order.
 *
 * Args:
 *   before: The order before the move.
 *   after: The order after the move.
 *
 * Returns:
 *   The moved ids, in their new order. An id that `before` does not hold counts as moved.
 */
export function movedIds(before: readonly string[], after: readonly string[]): string[] {
  const places = new Map(before.map((id, index) => [id, index]));
  // The longest list of ids that kept their order. `ends[n]` is the best last id of such a list of n + 1 ids.
  const ends: string[] = [];
  const previous = new Map<string, string | undefined>();
  for (const id of after) {
    const place = places.get(id);
    if (place === undefined || previous.has(id)) continue;
    const found = ends.findIndex((end) => places.get(end)! > place);
    const length = found < 0 ? ends.length : found;
    previous.set(id, ends[length - 1]);
    ends[length] = id;
  }
  const still = new Set<string>();
  for (let id = ends.at(-1); id !== undefined; id = previous.get(id)) still.add(id);
  return after.filter((id) => !still.has(id));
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

/**
 * Put the move that another window saved into this window's order, so each window keeps its own move.
 *
 * Args:
 *   mine: This window's order.
 *   before: The stored order that both windows started from.
 *   theirs: The stored order that the other window saved.
 *
 * Returns:
 *   This window's order with the other window's moved ids next to the neighbours that they
 *   have there. With no change by the other window it is `mine`.
 */
export function withTheirMoves(
  mine: readonly string[],
  before: readonly string[],
  theirs: readonly string[],
): string[] {
  const started = new Set(before);
  const here = new Set(mine);
  // A chat that only came into both lists was not moved there, so its place in this window counts.
  const moved = new Set(movedIds(before, theirs).filter((id) => started.has(id) || !here.has(id)));
  const order = mine.filter((id) => !moved.has(id));
  theirs.forEach((id, index) => {
    if (!moved.has(id)) return;
    const neighbour = theirs.slice(0, index).findLast((other) => order.includes(other));
    order.splice(neighbour === undefined ? 0 : order.indexOf(neighbour) + 1, 0, id);
  });
  return order;
}
