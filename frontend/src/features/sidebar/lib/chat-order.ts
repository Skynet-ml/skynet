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

/** What the list knows of a chat's place. Pinned chats and the others are two parts, each with its own order. */
export interface ChatPlace {
  id: string;
  pinned: boolean;
  /** Sorts as plain text. Null, or none for a web chat or an older engine: the engine has no place for the chat. */
  orderKey?: string | null;
}

/** A place directly after (1) or before (-1) the place that an engine key gives. */
export interface OwnPlace {
  key: string;
  side: 1 | -1;
}

/**
 * The places of the chats that have no engine key. A place names a key, not a chat, so it stays the same
 * when the engine's chat with that key moves, changes its part or goes away.
 */
export type OwnPlaces = Readonly<Record<string, OwnPlace>>;

const TOP: OwnPlace = { key: "", side: 1 };
// After each key that the engine makes.
const END: OwnPlace = { key: "\uffff", side: -1 };
const PARTS = [true, false] as const;

/** A chat keeps one place for each part, so an unpinned chat goes back to its old place, as in the engine. */
const slot = (id: string, pinned: boolean) => (pinned ? `pinned:${id}` : id);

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

function lookUp(chats: readonly ChatPlace[]) {
  const known = new Map(chats.map((chat) => [chat.id, chat]));
  return {
    known,
    keyOf: (id: string) => known.get(id)?.orderKey ?? null,
    isPinned: (id: string) => known.get(id)?.pinned ?? false,
  };
}

/**
 * The chats that the engine surely moved after this browser saved `ids`: they are in none of the longest
 * lists whose keys go up. They do not tell where a web chat was.
 */
function movedByEngine(ids: readonly string[], keyOf: (id: string) => string | null): ReadonlySet<string> {
  const keyed = ids.flatMap((id) => (keyOf(id) === null ? [] : [{ id, key: keyOf(id)! }]));
  if (keyed.every(({ key }, index) => index === 0 || keyed[index - 1]!.key < key)) return new Set();
  const upTo: number[] = [];
  keyed.forEach(({ key }, i) => {
    upTo[i] = 1 + Math.max(0, ...upTo.filter((_, j) => keyed[j]!.key < key));
  });
  const from: number[] = [];
  for (let i = keyed.length - 1; i >= 0; i--)
    from[i] = 1 + Math.max(0, ...from.filter((_, j) => j > i && keyed[j]!.key > keyed[i]!.key));
  const longest = Math.max(...upTo);
  return new Set(keyed.filter((_, i) => upTo[i]! + from[i]! - 1 < longest).map(({ id }) => id));
}

/**
 * Give a place to each chat that has no engine key.
 *
 * Args:
 *   ids: The whole order of this browser.
 *   chats: All chats that the list knows. The last entry of a chat counts.
 *   own: The places until now. They stay, but not those that a move changes.
 *   moved: The chats of moves that the engine's keys do not show for sure. No place uses their keys.
 *   hasMoves: True when `ids` has these moves, so each place next to a moved chat is new. Then the keys can
 *     also be older than `ids`: a place that is not sure stays open, and the next call without moves gives it.
 *
 * Returns:
 *   The places. A chat with no place yet goes directly after the chat of its part that is above it.
 */
export function ownPlaces(
  ids: readonly string[],
  chats: readonly ChatPlace[],
  own: OwnPlaces,
  moved: ReadonlySet<string> = new Set(),
  hasMoves = false,
): OwnPlaces {
  const { keyOf, isPinned } = lookUp(chats);
  const places: Record<string, OwnPlace> = { ...own };
  for (const pinned of PARTS) {
    const all = ids.filter((id) => isPinned(id) === pinned);
    const gone = hasMoves ? new Set<string>() : movedByEngine(all, keyOf);
    const part = all.filter((id) => !gone.has(id));
    const stays = (id: string) => keyOf(id) !== null && !moved.has(id);
    const keys = part.filter(stays).map((id) => keyOf(id)!);
    // Another move can wait for its key: then the keys do not tell where a moved chat is.
    const open = hasMoves && keys.some((key, index) => index > 0 && key < keys[index - 1]!);
    let above: OwnPlace | undefined = TOP;
    let up: string | undefined;
    part.forEach((id, index) => {
      const key = keyOf(id);
      if (key !== null) {
        up = id;
        above = moved.has(id) ? undefined : { key, side: 1 };
        return;
      }
      const name = slot(id, pinned);
      const down = part.slice(index + 1).find((other) => keyOf(other) !== null);
      const upMoved = up !== undefined && moved.has(up);
      const downMoved = down !== undefined && moved.has(down);
      let place: OwnPlace | undefined;
      if (own[name] && !hasMoves) place = own[name];
      else if (upMoved || downMoved) {
        if (!upMoved) place = up === undefined ? TOP : { key: keyOf(up)!, side: 1 };
        else if (!downMoved) place = down === undefined ? END : { key: keyOf(down)!, side: -1 };
        if (open) place = undefined;
      } else if (hasMoves) place = moved.has(id) ? (open ? undefined : above) : own[name];
      // A chat that the user pins or unpins goes to the top, as in the engine.
      else place = own[slot(id, !pinned)] ? TOP : above;
      if (place) places[name] = place;
      else delete places[name];
      above = place;
    });
  }
  return places;
}

/**
 * Make the order to show. The engine gives the order of its chats; each other chat has its own place
 * between them. Each part is a sort by place, so a change of one chat never changes the order of the others.
 *
 * Args:
 *   ids: This browser's order, which also holds the engine's chats.
 *   chats: All chats that the list knows. The last entry of a chat counts.
 *   own: The places of the chats that have no engine key.
 *   moves: The open moves, oldest first. The engine's order can have them already.
 *
 * Returns:
 *   The order with the moves: the pinned chats, then the others.
 */
export function withEngineOrder(
  ids: readonly string[],
  chats: readonly ChatPlace[],
  own: OwnPlaces,
  moves: readonly ChatMove[],
): readonly string[] {
  const { known, keyOf, isPinned } = lookUp(chats);
  const places = ownPlaces(ids, chats, own);
  return PARTS.flatMap((pinned) => {
    const inPart = (list: readonly string[]) => list.filter((id) => isPinned(id) === pinned);
    const others = inPart(ids)
      .filter((id) => keyOf(id) === null)
      .map((id) => ({ id, ...places[slot(id, pinned)]! }));
    const keyed = [...known.values()].flatMap(({ id, orderKey }) =>
      typeof orderKey === "string" && isPinned(id) === pinned ? [{ id, key: orderKey, side: 0 }] : [],
    );
    const sorted = [...keyed, ...others]
      .sort((a, b) => (a.key === b.key ? a.side - b.side : a.key < b.key ? -1 : 1))
      .map(({ id }) => id);
    return moves.reduce<readonly string[]>((order, move) => {
      // A done chat that has no place yet and did not move stays at the top.
      const placed = inPart(move.ids).filter(
        (id) => known.get(id)?.orderKey !== null || order.includes(id) || move.moved.includes(id),
      );
      return withMove(order, { ids: placed, moved: inPart(move.moved) });
    }, sorted);
  });
}
