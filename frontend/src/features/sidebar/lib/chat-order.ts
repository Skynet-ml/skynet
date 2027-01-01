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

/**
 * A position in the order of the engine: the key and the id that one of its chats had. Two chats can have the
 * same key, so the key alone is not a position. A chat with this place comes directly after that position.
 */
export interface OwnPlace {
  key: string;
  id: string;
}

/**
 * The places of the chats that have no engine key. A place keeps the key, so it stays the same when the
 * engine's chat moves, changes its part or goes away.
 */
export type OwnPlaces = Readonly<Record<string, OwnPlace>>;

/** Before each chat of the engine. */
const TOP: OwnPlace = { key: "", id: "" };
const PARTS = [true, false] as const;

/** A chat keeps one place for each part, so an unpinned chat goes back to its old place, as in the engine. */
const slot = (id: string, pinned: boolean) => (pinned ? `pinned:${id}` : id);

/** T3's own order of its chats (`threadSort.ts`): the key as plain text, then the id. */
const compare = (a: OwnPlace, b: OwnPlace) => (a.key < b.key ? -1 : a.key > b.key ? 1 : a.id.localeCompare(b.id));

/** The places without those of the chats that `isOut` names, for both parts. */
export function withoutPlaces(places: OwnPlaces, isOut: (id: string) => boolean): OwnPlaces {
  return Object.fromEntries(
    Object.entries(places).filter(([name]) => !isOut(name) && !isOut(name.replace(/^pinned:/, ""))),
  );
}

/** One move of the user. */
export interface ChatMove {
  /** The whole order after the move. */
  ids: readonly string[];
  /** The chats that moved. */
  moved: readonly string[];
  /** The chats that were pinned at the move. */
  pinned?: readonly string[];
  /** True when the kept order has the move and the engine did not answer yet. */
  sent?: boolean;
}

/** The chats whose keys do not tell where they are in the kept order. */
export const sentChats = (moves: readonly ChatMove[]): ReadonlySet<string> =>
  new Set(moves.flatMap((move) => (move.sent ? move.moved : [])));

/**
 * Put one move into an order that can have newer moves of other chats.
 *
 * Args:
 *   order: The order to change.
 *   move: The move. Only the places of its moved chats, and of chats that `order` does not hold, count.
 *   isNear: False if the place of the other chat does not tell where the moved chat goes.
 *
 * Returns:
 *   The order with each of these chats after the nearest such chat that is before it in the move, or at the top.
 */
export function withMove(
  order: readonly string[],
  { ids, moved }: ChatMove,
  isNear: (id: string, other: string) => boolean = () => true,
): readonly string[] {
  const moving = new Set([...moved, ...ids.filter((id) => !order.includes(id))]);
  const next = order.filter((id) => !moving.has(id));
  ids.forEach((id, index) => {
    if (!moving.has(id)) return;
    const neighbour = ids.slice(0, index).findLast((other) => next.includes(other) && isNear(id, other));
    const top = Math.max(0, next.findIndex((other) => isNear(id, other)));
    next.splice(neighbour === undefined ? top : next.indexOf(neighbour) + 1, 0, id);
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
 * Put moves into an order. A chat that the user pinned or unpinned after a move does not move with it, and no
 * chat goes after it: the pin is newer.
 */
export function withMoves(
  order: readonly string[],
  moves: readonly ChatMove[],
  chats: readonly ChatPlace[],
): readonly string[] {
  const { known, isPinned } = lookUp(chats);
  return moves.reduce((next, { ids, moved, pinned }) => {
    const isSame = (id: string) => !pinned || !known.has(id) || isPinned(id) === pinned.includes(id);
    return withMove(
      next,
      { ids, moved: moved.filter(isSame) },
      (id, other) => isSame(other) && (!known.has(id) || !known.has(other) || isPinned(id) === isPinned(other)),
    );
  }, order);
}

/** The chats of `ids` that are pinned. For a chat that is not in `chats`, `before` tells it. */
export function pinnedOf(
  ids: readonly string[],
  chats: readonly ChatPlace[],
  before: readonly string[] | null,
): readonly string[] {
  const { known } = lookUp(chats);
  return ids.filter((id) => known.get(id)?.pinned ?? before?.includes(id) ?? false);
}

/** An order that a window showed, and the chats that were pinned in it. */
export interface SeenOrder {
  ids: readonly string[];
  pinned: readonly string[] | null;
}

/**
 * Put each web chat that the user pinned or unpinned after `ids` was saved in its place of its new part, as in
 * the engine: its old place there, or the top. Between web chats with the same place, `ids` decides.
 *
 * Args:
 *   ids: The whole order.
 *   chats: All chats that the list knows. The last entry of a chat counts.
 *   own: The places of the chats that have no engine key. Null: not known, so these chats go to the top.
 *   pinnedThen: The chats that were pinned when `ids` was saved. Null: not known, so only a
 *     chat that has a place in the other part and none in its own part moves.
 *   seen: Orders that the window knew before, the best first. A chat with no place in `own` stays where it was
 *     in its part in the first of them that has it there.
 *
 * Returns:
 *   The order with these chats in their places. All others stay in their order.
 */
export function withNewPins(
  ids: readonly string[],
  chats: readonly ChatPlace[],
  own: OwnPlaces | null,
  pinnedThen: readonly string[] | null,
  seen: readonly SeenOrder[] = [],
): readonly string[] {
  const { known, keyOf, isPinned } = lookUp(chats);
  // The engine gives null to its chats with no place.
  const isWeb = (id: string) => known.has(id) && known.get(id)!.orderKey === undefined;
  const isChanged = (id: string) =>
    pinnedThen
      ? isPinned(id) !== pinnedThen.includes(id)
      : !own?.[slot(id, isPinned(id))] && !!own?.[slot(id, !isPinned(id))];
  const changed = ids.filter((id) => isWeb(id) && isChanged(id));
  // A new list makes the hook send an unsent order again, so an order that did not change stays the same list.
  if (changed.length === 0) return ids;
  const placeOf = (id: string) => {
    const key = keyOf(id);
    return key === null ? (own?.[slot(id, isPinned(id))] ?? TOP) : { key, id };
  };
  let next = ids.filter((id) => !changed.includes(id));
  const seenIn = (id: string) =>
    own?.[slot(id, isPinned(id))]
      ? undefined
      : seen.find((order) => order.ids.includes(id) && (order.pinned?.includes(id) ?? false) === isPinned(id));
  for (const order of seen) {
    const moved = changed.filter((id) => seenIn(id) === order);
    const orderIds = order.ids.filter((id) => next.includes(id) || moved.includes(id));
    next = [...withMoves(next, [{ ids: orderIds, moved }], chats)];
  }
  for (const id of changed.filter((id) => !seenIn(id))) {
    const place = placeOf(id);
    const part = next.filter((other) => known.has(other) && isPinned(other) === isPinned(id));
    const firstKeyed = part.findIndex((other) => keyOf(other) !== null);
    const isBefore = part.map((other, index) => {
      // Without places, only the web chats above the first engine chat are known to be at the top.
      if (own === null && keyOf(other) === null && index > firstKeyed) return false;
      // Between equal places, `ids` decides, as in `withEngineOrder`.
      return (compare(placeOf(other), place) || (keyOf(other) === null ? ids.indexOf(other) - ids.indexOf(id) : -1)) < 0;
    });
    const below = part[place.id === TOP.id ? isBefore.indexOf(false) : isBefore.lastIndexOf(true) + 1];
    next.splice(below === undefined ? next.length : next.indexOf(below), 0, id);
  }
  return next;
}

/**
 * The chats that the engine surely moved after this browser saved `ids`: they are in none of the longest
 * lists that are in the engine's order. They do not tell where a web chat was.
 */
function movedByEngine(ids: readonly string[], keyOf: (id: string) => string | null): ReadonlySet<string> {
  const keyed = ids.flatMap((id) => (keyOf(id) === null ? [] : [{ id, key: keyOf(id)! }]));
  if (keyed.every((chat, index) => index === 0 || compare(keyed[index - 1]!, chat) < 0)) return new Set();
  const upTo: number[] = [];
  keyed.forEach((chat, i) => {
    upTo[i] = 1 + Math.max(0, ...upTo.filter((_, j) => compare(keyed[j]!, chat) < 0));
  });
  const from: number[] = [];
  for (let i = keyed.length - 1; i >= 0; i--)
    from[i] = 1 + Math.max(0, ...from.filter((_, j) => j > i && compare(keyed[i]!, keyed[j]!) < 0));
  const longest = Math.max(...upTo);
  return new Set(keyed.filter((_, i) => upTo[i]! + from[i]! - 1 < longest).map(({ id }) => id));
}

/**
 * Give a place to each chat that has no engine key.
 *
 * Args:
 *   ids: The whole order of this browser.
 *   chats: All chats that the list knows. The last entry of a chat counts.
 *   own: The places until now.
 *   moved: The chats of the sent move. Their keys do not tell where they are in `ids`.
 *   seen: True when the user sees `ids` now. Then a place that is not between its neighbours in `ids` is
 *     old. Else `ids` can be older than the engine's order, and each place stays.
 *
 * Returns:
 *   The places. A chat with no place yet goes directly after the chat of its part that is above it.
 */
export function ownPlaces(
  ids: readonly string[],
  chats: readonly ChatPlace[],
  own: OwnPlaces,
  { moved = new Set(), seen = false }: { moved?: ReadonlySet<string>; seen?: boolean } = {},
): OwnPlaces {
  const { keyOf, isPinned } = lookUp(chats);
  const places: Record<string, OwnPlace> = { ...own };
  for (const pinned of PARTS) {
    const all = ids.filter((id) => isPinned(id) === pinned && !(keyOf(id) !== null && moved.has(id)));
    const gone = movedByEngine(all, keyOf);
    const part = all.filter((id) => !gone.has(id));
    let above = TOP;
    part.forEach((id, index) => {
      const key = keyOf(id);
      if (key !== null) {
        above = { key, id };
        return;
      }
      const old = own[slot(id, pinned)];
      const below = part.slice(index + 1).find((other) => keyOf(other) !== null);
      const fits = (place: OwnPlace) =>
        compare(above, place) <= 0 && (below === undefined || compare(place, { key: keyOf(below)!, id: below }) < 0);
      if (old && (!seen || fits(old))) above = old;
      places[slot(id, pinned)] = above;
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
  const places = ownPlaces(ids, chats, own, { moved: sentChats(moves) });
  return PARTS.flatMap((pinned) => {
    const inPart = (list: readonly string[]) => list.filter((id) => isPinned(id) === pinned);
    const others = inPart(ids)
      .filter((id) => keyOf(id) === null)
      .map((id) => ({ id, place: places[slot(id, pinned)]!, side: 1 }));
    const keyed = [...known.values()].flatMap(({ id, orderKey }) =>
      typeof orderKey === "string" && isPinned(id) === pinned ? [{ id, place: { key: orderKey, id }, side: 0 }] : [],
    );
    const sorted = [...keyed, ...others]
      .sort((a, b) => compare(a.place, b.place) || a.side - b.side)
      .map(({ id }) => id);
    return moves.reduce<readonly string[]>((order, move) => {
      // A done chat that has no place yet and did not move stays at the top.
      const placed = inPart(move.ids).filter(
        (id) => known.get(id)?.orderKey !== null || order.includes(id) || move.moved.includes(id),
      );
      return withMoves(order, [{ ...move, ids: placed, moved: inPart(move.moved) }], chats);
    }, sorted);
  });
}
