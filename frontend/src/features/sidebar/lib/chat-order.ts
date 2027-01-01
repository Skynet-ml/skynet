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
 *   stored: The stored ids before the move.
 *   shownIds: The ids of all rows on view before the move, in the order on view.
 *   nextIds: The ids of the moved row's own group, in their new order.
 *   movedId: The row that the user moved.
 *
 * Returns:
 *   The new stored order. Only the moved id changes its place: it goes directly after the row above
 *   it in its group, or, at the top, before the row below it.
 */
export function moveId(
  stored: readonly string[],
  shownIds: readonly string[],
  nextIds: readonly string[],
  movedId: string,
): string[] {
  const fresh = shownIds.filter((id) => !stored.includes(id));
  const next = [...fresh, ...stored].filter((id) => id !== movedId);
  const at = nextIds.indexOf(movedId);
  next.splice(at > 0 ? next.indexOf(nextIds[at - 1]!) + 1 : next.indexOf(nextIds[1]!), 0, movedId);
  return next;
}

/** What the engine tells of a chat's place. */
export interface EnginePlace {
  id: string;
  pinned: boolean;
  /** Sorts as plain text. Null, or none from an older engine: the chat has no place in the engine's order. */
  orderKey?: string | null;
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
 * Make the order to show. The engine gives the order of its chats. Each other chat goes directly
 * after the chat that is above it in this browser's order, or to the top.
 *
 * Args:
 *   ids: This browser's order, which also holds the engine's chats.
 *   places: The engine's chats. Pinned chats and the others have separate orders.
 *   moves: The open moves, oldest first. The engine's order can have them already.
 *
 * Returns:
 *   The order with the moves: the pinned chats of the engine, then its others, with the other chats between.
 */
export function withEngineOrder(
  ids: readonly string[],
  places: readonly EnginePlace[],
  moves: readonly ChatMove[],
): readonly string[] {
  const engine = [true, false].flatMap((pinned) => {
    const sorted = places
      .filter((chat) => chat.pinned === pinned && typeof chat.orderKey === "string")
      .sort((a, b) => (a.orderKey! < b.orderKey! ? -1 : Number(a.orderKey! > b.orderKey!)))
      .map((chat) => chat.id);
    const own = (list: readonly string[]) => list.filter((id) => sorted.includes(id));
    return moves.reduce<readonly string[]>(
      (order, move) => withMove(order, { ids: own(move.ids), moved: own(move.moved) }),
      sorted,
    );
  });
  // The chats that the engine's order does not hold take their places from this browser's order.
  return withMove(engine, { ids: moves.reduce(withMove, ids), moved: [] });
}
