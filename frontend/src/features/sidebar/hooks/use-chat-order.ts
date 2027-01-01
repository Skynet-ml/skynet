import * as React from "react";
import { toast } from "react-toastify";
import { isChatDeleted, onChatDeleting } from "@/features/agent-panel/deleted-chats";
import { EngineError, engineCall } from "@/features/local-engine";
import {
  engineHasChats,
  isKnownEngineChat,
  knownEngineChats,
  onEngineChats,
} from "@/features/local-engine/chats";
import type { ChatOrderKeys, ChatSummary } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import {
  ownPlaces,
  pinnedOf,
  sentChats,
  withEngineOrder,
  withMoves,
  withNewPins,
  withoutPlaces,
  type ChatMove,
  type ChatPlace,
  type OwnPlace,
  type OwnPlaces,
  type SeenOrder,
} from "../lib/chat-order";
import { readIdList, writeIdList } from "../lib/id-list";

// The place of each web chat, and of each chat while the engine is off, stays in this browser.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
/** Set when the engine has the order that this browser kept before the engine kept one. */
const ORDER_COPIED_KEY = "app.sidebar.chats.order_in_engine";
/** The id of the last move in this browser's order that the engine did not get. */
const ORDER_UNSENT_KEY = "app.sidebar.chats.order_unsent";
/**
 * The places of the web chats between the engine's keys, from the time when the user saw them there. Null while
 * the engine's keys can all change: then the order counts, and a window must ask the engine for its keys.
 */
const ORDER_PLACES_KEY = "app.sidebar.chats.order_places";
/**
 * The chats that were pinned for the window that saved the order, when it did. Each window learns a pin of a web
 * chat at another time.
 */
const ORDER_PINNED_KEY = "app.sidebar.chats.order_pinned";
const ORDER_LOCK = "app.sidebar.chats.order";
const NO_CHATS: readonly ChatSummary[] = [];

/** A move that waits for the engine's answer. */
interface Move extends ChatMove {
  number: number;
}

/**
 * The key of a chat from the engine's answer, and the keys that it had before, oldest first. The engine's lists can
 * come late, and show these keys in this order. With another key, the list is newer.
 */
type NewKeys = Readonly<Record<string, { key: string; was: ReadonlyArray<string | null> }>>;

/** All that this window knows of the order. */
interface ChatOrder {
  /** The order that this browser keeps, without the open moves. */
  ids: readonly string[];
  /** The id of the last move in `ids` that the engine did not get; null when it has all. */
  unsent: string | null;
  copied: boolean;
  /** Null while the engine's keys can all change. */
  places: OwnPlaces | null;
  /** The keys of the answers that this window got and that the engine's list does not show yet. */
  newKeys: NewKeys;
  /** The engine's list, when it is older than the order that another window kept. That order shows until the next list. */
  behind: readonly ChatSummary[] | null;
  /** The chats that were pinned for the window that made `ids`. Null: not known. */
  pinned: readonly string[] | null;
  /**
   * What this window showed before it took the order of another window, then that order. A later order can
   * come from a window with older pins.
   */
  seen: readonly SeenOrder[];
  /** The open moves, oldest first. They show on top of `ids`. */
  moves: readonly Move[];
  /**
   * The moves in `ids` that a full storage did not take, so only this window has them.
   * Limit: a restart loses such a move if the engine did not get it.
   */
  unsaved: readonly ChatMove[];
}

const EMPTY: ChatOrder = {
  ids: [],
  unsent: null,
  copied: true,
  places: {},
  newKeys: {},
  behind: null,
  pinned: null,
  seen: [],
  moves: [],
  unsaved: [],
};

/**
 * The new keys without those that the engine's list shows, and without the old keys that it is past. A key of another
 * device makes the list newer than all of them.
 */
function notListed(newKeys: NewKeys, known: readonly ChatSummary[]): NewKeys {
  const left: Record<string, NewKeys[string]> = {};
  for (const { id, orderKey } of known) {
    const change = newKeys[id];
    if (!change || (change.key === orderKey && !change.was.includes(change.key))) continue;
    const at = change.was.indexOf(orderKey ?? null);
    if (at < 0) return {};
    left[id] = { key: change.key, was: change.was.slice(at) };
  }
  return left;
}

/** The engine's chats, with the keys of its answers that its list does not show yet. */
function withNewKeys({ newKeys }: ChatOrder, known: readonly ChatSummary[]): readonly ChatSummary[] {
  return known.map((chat) => {
    const change = newKeys[chat.id];
    return change?.was.includes(chat.orderKey ?? null) ? { ...chat, orderKey: change.key } : chat;
  });
}

/** The kept order counts, not the engine's keys that this window knows. */
function keptCounts({ unsent, copied, places, behind }: ChatOrder, engineOn: boolean, known: readonly ChatSummary[]) {
  return !engineOn || !copied || unsent !== null || places === null || behind === known;
}

/** The kept order, with each pin and unpin of a web chat that came after it. */
const withPins = (
  { ids, places, pinned, seen }: ChatOrder,
  known: readonly ChatSummary[],
  rows: readonly ChatPlace[],
) => withNewPins(ids, [...rows, ...known], places, pinned, seen);

/** The order to show: the kept order with the engine's order, and with `moves`. */
function settled(
  state: ChatOrder,
  engineOn: boolean,
  known: readonly ChatSummary[],
  rows: readonly ChatPlace[],
  moves: readonly ChatMove[],
): readonly string[] {
  const ids = withPins(state, known, rows);
  // The kept order is newer than the places of its chats.
  if (keptCounts(state, engineOn, known)) return withMoves(ids, moves, [...rows, ...known]);
  return withEngineOrder(ids, [...rows, ...withNewKeys(state, known)], state.places ?? {}, moves);
}

/** The order that the user sees without the open moves, as the kept order, and the chats that are pinned in it. */
function asShown(state: ChatOrder, engineOn: boolean, rows: readonly ChatPlace[]): SeenOrder {
  const known = knownEngineChats();
  const ids = settled(state, engineOn, known, rows, []);
  return { ids, pinned: pinnedOf(ids, [...rows, ...known], state.pinned) };
}

function isCopied(): boolean {
  try {
    return window.localStorage.getItem(ORDER_COPIED_KEY) !== null;
  } catch {
    return true;
  }
}

function noteCopied(): void {
  try {
    window.localStorage.setItem(ORDER_COPIED_KEY, "1");
  } catch {
    // The engine keeps its own order when the same list comes again.
  }
}

/** A value of the storage, or null. Each value is read on its own, so a broken one does not hide the others. */
function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function readPlaces(): OwnPlaces | null {
  try {
    const raw = JSON.parse(readStored(ORDER_PLACES_KEY) ?? "{}") as Record<string, Partial<OwnPlace> | null> | null;
    if (raw === null) return null;
    return Object.fromEntries(
      Object.entries(raw).filter(
        (entry): entry is [string, OwnPlace] => typeof entry[1]?.key === "string" && typeof entry[1].id === "string",
      ),
    );
  } catch {
    return {};
  }
}

/** An older app, a full storage or a broken value gives null. Then no chat counts as pinned after the order. */
function readPinned(): string[] | null {
  try {
    const raw: unknown = JSON.parse(readStored(ORDER_PINNED_KEY) ?? "null");
    return Array.isArray(raw) ? raw.filter((id): id is string => typeof id === "string") : null;
  } catch {
    return null;
  }
}

interface Shared {
  ids: readonly string[];
  unsent: string | null;
  places: OwnPlaces | null;
  pinned: readonly string[] | null;
}

/** What the windows of this browser share. */
function readShared(): Shared {
  const ids = readIdList(CHAT_ORDER_KEY);
  return {
    ids,
    unsent: ids.length > 0 ? readStored(ORDER_UNSENT_KEY) : null,
    places: readPlaces(),
    pinned: readPinned(),
  };
}

function writePlaces(places: OwnPlaces | null): void {
  try {
    window.localStorage.setItem(ORDER_PLACES_KEY, JSON.stringify(places));
  } catch {
    // The value stays for this visit only.
  }
}

function writeShared({ ids, unsent, places, pinned }: Shared): void {
  writeIdList(CHAT_ORDER_KEY, ids);
  writePlaces(places);
  // With a full storage the old list is still there, and the mark and the pinned chats are not about that one.
  const saved = same(readIdList(CHAT_ORDER_KEY), ids);
  try {
    if (unsent === null) window.localStorage.removeItem(ORDER_UNSENT_KEY);
    else if (saved) window.localStorage.setItem(ORDER_UNSENT_KEY, unsent);
    if (!saved) return;
    // If the storage takes the order only, no value is there, and not the one of another order.
    window.localStorage.removeItem(ORDER_PINNED_KEY);
    if (pinned !== null) window.localStorage.setItem(ORDER_PINNED_KEY, JSON.stringify(pinned));
  } catch {
    // The move still goes to the engine in this visit.
  }
}

/** `crypto.randomUUID` is not there on a plain http page. */
const newMark = () => `${Date.now()}-${Math.random()}`;

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((id, index) => id === b[index]);

const samePlaces = (a: OwnPlaces | null, b: OwnPlaces | null) => JSON.stringify(a) === JSON.stringify(b);

const sameOrder = (a: Shared, b: Shared) =>
  same(a.ids, b.ids) && a.unsent === b.unsent && JSON.stringify(a.pinned) === JSON.stringify(b.pinned);

const noAnswer = (error: unknown) => error instanceof EngineError && error.code === "disconnected";

/**
 * The manual order of the chats. The engine keeps the order of its own chats; this browser
 * keeps where the web chats are between them, and all of it while the engine is off.
 *
 * The windows share the order and its unsent mark. One call goes at a time for all windows, and
 * each window reads the shared order before and after it, and puts only its own moves into it.
 * The mark has a new id for each move, so a call ends only the mark that was there when it started.
 * `rows` tells which web chats are pinned.
 * Before a call that can change all keys, the order with the move goes into the storage without places. The
 * window that makes the places again is this one, or any other that gets the engine's keys with an empty move.
 * Limit: a window that closes during an open call loses that move if the engine did not get it.
 */
export function useChatOrder(rows: readonly ChatPlace[]): {
  order: readonly string[];
  changeOrder: (ids: string[], movedId: string) => void;
} {
  const engineOn = React.useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const known = React.useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  // The stored order loads after the first paint, so server and client markup match.
  const [shown, setShown] = React.useState(EMPTY);
  const now = React.useRef(EMPTY);
  const rowsNow = React.useRef(rows);
  React.useLayoutEffect(() => void (rowsNow.current = rows), [rows]);
  const update = React.useCallback((change: Partial<ChatOrder>) => {
    now.current = { ...now.current, ...change };
    setShown(now.current);
  }, []);
  /** The storage as this window last read or wrote it. A difference is a move of another window. */
  const held = React.useRef<Shared>({ ids: [], unsent: null, places: {}, pinned: null });
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readShared();
    const { unsent, unsaved } = now.current;
    if (sameOrder(before, theirs) && samePlaces(before.places, theirs.places)) return;
    held.current = theirs;
    if (!now.current.copied && isCopied()) update({ copied: true });
    // The places of the other window do not hold the moves that only this window has.
    if (sameOrder(before, theirs) && before.places !== null)
      return unsaved.length > 0 ? undefined : update({ places: theirs.places });
    const known = knownEngineChats();
    const engineOn = engineHasChats();
    const seen = [asShown(now.current, engineOn, rowsNow.current), { ids: theirs.ids, pinned: theirs.pinned }];
    const mine = settled({ ...now.current, ...theirs, seen, behind: null }, engineOn, known, rowsNow.current, []);
    // The kept order can mix the pinned chats with the others; each part has its own order.
    const pinned = new Set(pinnedOf(theirs.ids, [...rowsNow.current, ...known], theirs.pinned));
    const agrees = [true, false].every((part) => {
      const inPart = (ids: readonly string[]) => ids.filter((id) => pinned.has(id) === part && theirs.ids.includes(id));
      return same(inPart(mine), inPart(theirs.ids));
    });
    update({
      behind: agrees ? null : known,
      pinned: theirs.pinned,
      seen,
      ids: withMoves(theirs.ids, unsaved, [...rowsNow.current, ...known]),
      // No other window has these moves, so no other window can end their mark.
      unsent: unsaved.length > 0 && unsent !== null ? unsent : theirs.unsent,
      places: unsaved.length > 0 ? {} : theirs.places,
    });
  }, [update]);
  /** Puts moves into the shared order. `answer` is what the engine said about them. */
  const keep = React.useCallback(
    (added: readonly ChatMove[], unsent: string | null, change: Partial<ChatOrder>, answer?: ChatOrderKeys) => {
      const known = knownEngineChats();
      // After new keys for all chats, no old place is right: the kept order gives the places. Without new keys,
      // the engine's order counts, with each move that another device made during the call.
      const renewed = answer ? answer.rewritten : now.current.places === null;
      const before = now.current;
      const start = withPins(before, known, rowsNow.current);
      const startPins = pinnedOf(start, [...rowsNow.current, ...known], before.pinned);
      const order = renewed
        ? withMoves(start, added, [...rowsNow.current, ...known])
        : settled(
            { ...before, ...change, unsent, ids: start, pinned: startPins, places: before.places ?? {} },
            engineHasChats(),
            known,
            rowsNow.current,
            added,
          );
      const ids = order.filter((id) => !isChatDeleted(id));
      const next = { ...now.current, ...change };
      const own = renewed ? {} : (next.places ?? {});
      const chats = [...rowsNow.current, ...withNewKeys(next, known)];
      const listed = new Set(chats.map((chat) => chat.id));
      // With the engine off, the chats that moved get their new places from `ids` with its next list.
      const places = !engineHasChats()
        ? withoutPlaces(own, (id) => added.some((move) => move.moved.includes(id)))
        : unsent !== null || (renewed && next.behind === known)
          ? own
          : ownPlaces(ids.filter((id) => listed.has(id)), chats, own, { seen: true });
      const pinned = pinnedOf(ids, chats, before.pinned);
      writeShared({ ids, unsent, places, pinned });
      held.current = readShared();
      const saved = same(held.current.ids, ids) && held.current.unsent === unsent;
      update({ ...change, ids, unsent, places, pinned, unsaved: saved ? [] : [...now.current.unsaved, ...added] });
    },
    [update],
  );
  /** Puts new places into the storage too. */
  const replace = React.useCallback(
    (places: OwnPlaces) => {
      if (samePlaces(places, now.current.places)) return;
      // With moves that only this window has, the places are not those of the shared order.
      if (now.current.unsaved.length === 0) {
        writePlaces(places);
        held.current = readShared();
      }
      update({ places });
    },
    [update],
  );
  React.useEffect(() => {
    held.current = readShared();
    const { ids } = held.current;
    update({ ...held.current, copied: ids.length === 0 || isCopied() });
    const changed = (event: StorageEvent) => {
      if ([CHAT_ORDER_KEY, ORDER_UNSENT_KEY, ORDER_PLACES_KEY, ORDER_PINNED_KEY].includes(event.key ?? "")) takeTheirs();
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [takeTheirs, update]);
  // A chat that is only missing from a list keeps its places: the list can be a part, or still load.
  React.useEffect(
    () =>
      onChatDeleting(() => {
        takeTheirs();
        const { ids, unsent, places, unsaved } = now.current;
        if (!ids.some(isChatDeleted)) return;
        const { ids: shownIds, pinned } = asShown(now.current, engineHasChats(), rowsNow.current);
        const isLeft = (id: string) => !isChatDeleted(id);
        const left = {
          ids: shownIds.filter(isLeft),
          pinned: pinned && pinned.filter(isLeft),
          places: places && withoutPlaces(places, isChatDeleted),
        };
        if (unsaved.length === 0) {
          writeShared({ ...left, unsent });
          held.current = readShared();
        }
        update(left);
      }),
    [takeTheirs, update],
  );

  // Each list counts, also one that React does not show: a chat can come back to an old key.
  React.useEffect(
    () => onEngineChats(() => update({ newKeys: notListed(now.current.newKeys, knownEngineChats()) })),
    [update],
  );

  const queue = React.useRef<Promise<void>>(Promise.resolve());
  /** One call after the other: the engine works out each move from the one before. */
  const inTurn = React.useCallback((work: () => Promise<void>) => {
    // A plain http page has no locks, so there each window has its own queue. Limit: if two windows
    // call at the same time, an unsent list that the engine gets last can undo the other window's move.
    if (navigator.locks) void navigator.locks.request(ORDER_LOCK, work);
    else queue.current = queue.current.then(work);
  }, []);
  /** Calls the engine. Returns its answer, and the change of this window's state that the answer makes. */
  const call = React.useCallback(async (method: "setOrder" | "adoptOrder", ...args: string[][]) => {
    // The engine's list passes each key of a chat in order. The keys that it shows during the call are older than
    // the answer's key, until it shows that key. They can come from an earlier call that had no answer.
    const seen = new Map<string, Array<string | null>>();
    const look = () => {
      for (const { id, orderKey = null } of knownEngineChats()) {
        const keys = seen.get(id) ?? [];
        if (keys.at(-1) !== orderKey) seen.set(id, [...keys, orderKey]);
      }
    };
    look();
    const start = held.current;
    const { newKeys: before } = now.current;
    const stop = onEngineChats(look);
    const answer = await engineCall<ChatOrderKeys>("organise", method, ...args).finally(stop);
    takeTheirs();
    const newKeys = { ...now.current.newKeys };
    // The whole list is older while it did not show the answer's key of one chat.
    const isOld = Object.entries(answer.keys).some(([id, key]) => !seen.get(id)?.includes(key));
    for (const [id, key] of Object.entries(answer.keys)) {
      const old = before[id];
      const path = old ? [...old.was, old.key] : [];
      const shown = seen.get(id) ?? [null];
      const was = [...path, ...shown.filter((key) => !path.includes(key))];
      if (was.at(-1) === key || (!isOld && !path.includes(key))) continue;
      newKeys[id] = { key, was };
    }
    const list = knownEngineChats();
    // An order that another window kept during the call can be newer than the answer. It counts until the next list.
    const behind = sameOrder(held.current, start) ? null : list;
    return { answer, change: { newKeys: notListed(newKeys, list), copied: true, behind } };
  }, [takeTheirs]);
  /** Sends an open move. With null: the order that the engine did not get, or an empty move that gives its keys. */
  const send = React.useCallback(
    (number: number | null) => {
      const find = () => now.current.moves.filter((move) => move.number === number);
      inTurn(async () => {
        takeTheirs();
        const before = find();
        if (before.length === 0 && (number !== null || (now.current.unsent === null && now.current.places !== null))) return;
        // The engine puts only the moved chats in their new places, so the move of another window
        // stays. While the engine does not have the old order, or a move that waits in this browser,
        // the whole list goes: it holds them.
        const mark = now.current.unsent;
        const sharedMark = held.current.unsent;
        const whole = mark !== null || !isCopied();
        // T3 can give all chats new keys. Then this order gives the new places of the web chats.
        update(asShown(now.current, engineHasChats(), rowsNow.current));
        const chats = [...rowsNow.current, ...knownEngineChats()];
        const sent = withMoves(now.current.ids, before, chats).filter(isKnownEngineChat);
        const moved = before.flatMap((move) => move.moved);
        // T3 probably gives all chats new keys for more than one move, for a pinned chat with no own key ("~"),
        // and between equal keys. Its answer tells if it did.
        const keys = withNewKeys(now.current, knownEngineChats()).flatMap(({ id, pinned, orderKey }) =>
          orderKey && sent.includes(id) ? [`${pinned} ${orderKey}`] : [],
        );
        const rewrite =
          whole || moved.length > 1 || keys.some((key) => key.startsWith("true ~")) || new Set(keys).size < keys.length;
        const start = now.current.ids;
        // This window can close before the answer, and another window can send the whole list. So the shared order
        // has the move before the engine does. With a mark the whole list goes again, so the order is enough.
        // The old places of the chats that move are wrong from now on.
        const startPins = now.current.pinned ?? undefined;
        const ids = withMoves(start, before, chats);
        const old = now.current.places;
        const places = rewrite && mark === null ? null : old && withoutPlaces(old, (id) => moved.includes(id));
        writeShared({ ids, unsent: mark, places, pinned: now.current.pinned });
        held.current = readShared();
        update({
          ids,
          places,
          moves: now.current.moves.map((move) => (move.number === number ? { ...move, sent: true } : move)),
        });
        let failed: "refused" | "no answer" | null = null;
        let done: Awaited<ReturnType<typeof call>> | undefined;
        try {
          done = await (whole ? call("setOrder", sent) : call("setOrder", sent, moved.filter(isKnownEngineChat)));
          noteCopied();
        } catch (error) {
          failed = noAnswer(error) ? "no answer" : "refused";
        }
        takeTheirs();
        const after = find();
        // A newer move with the engine off holds this one, and goes to the engine later.
        if (number !== null && after.length === 0) return;
        const moves = now.current.moves.filter((move) => move.number !== number);
        if (failed === "no answer") {
          // The engine can refuse the whole list later. Then the web chats need their old places again.
          if (now.current.places === null) update({ places: old && withoutPlaces(old, (id) => moved.includes(id)) });
          if (number !== null) keep(after, newMark(), { moves });
          return;
        }
        if (failed === "refused" && number !== null) {
          // The order of the next move holds this one too, so the engine gets its chats with that move.
          const [next, ...later] = moves;
          // The chats of this move go back to where they were.
          const undone = { ids: start, moved, pinned: startPins };
          const { ids: last, places: newPlaces } = now.current;
          update({
            ids: withMoves(last, [undone], [...rowsNow.current, ...knownEngineChats()]),
            places: newPlaces && {
              ...withoutPlaces(newPlaces, (id) => moved.includes(id)),
              ...withoutPlaces(old ?? {}, (id) => !moved.includes(id.replace(/^pinned:/, ""))),
            },
          });
          keep([], now.current.unsent, {});
          update({
            moves: next ? [{ ...next, moved: [...new Set([...moved, ...next.moved])] }, ...later] : [],
          });
          if (!next) toast.error(msg("organise_chats.change_failed"));
          return;
        }
        // A new mark is a move that came during the call, so the list goes again.
        const ended = now.current.unsent === mark && held.current.unsent === sharedMark;
        // The places stayed for a refusal. The engine now has the whole kept order, so that order gives new ones.
        if (done && mark !== null) update({ places: {} });
        keep(after, ended ? null : now.current.unsent, { ...done?.change, moves }, done?.answer);
        if (failed && mark !== null) toast.error(msg("organise_chats.change_failed"));
      });
    },
    [call, inTurn, keep, takeTheirs, update],
  );

  const { ids: stored, unsent, copied } = shown;
  // Another window, or one that closed, started a call that can change all keys.
  const needsKeys = copied && shown.places === null && shown.moves.length === 0;
  const copying = React.useRef(false);
  React.useEffect(() => {
    if ((copied && unsent === null && !needsKeys) || !engineOn) return;
    const places = new Map(known.map((chat) => [chat.id, chat]));
    const ids = stored.filter((id) => typeof places.get(id)?.orderKey === "string");
    if (ids.length === 0) return;
    // A move that the engine did not get goes to it with its next list.
    if (unsent !== null || needsKeys) return send(null);
    if (copying.current) return;
    copying.current = true;
    // In turn with the moves: a late copy of the old order must not go over a move.
    inTurn(async () => {
      try {
        takeTheirs();
        // The whole order goes, or went, to the engine with a move.
        if (now.current.unsent !== null) return;
        // Another window can have copied it: then the storage has the new keys.
        if (isCopied()) return update({ copied: true });
        const { answer, change } = await call("adoptOrder", ids);
        takeTheirs();
        noteCopied();
        keep([], now.current.unsent, change, answer);
      } catch {
        // The next list of the engine tries again. Until then the browser's order shows.
      } finally {
        copying.current = false;
      }
    });
  }, [copied, unsent, needsKeys, engineOn, known, stored, send, call, keep, inTurn, takeTheirs, update]);

  // Each place stays from the first list on, so a later change of the chat above does not count.
  React.useEffect(() => {
    if (!engineOn) return;
    // Another window changed the order: its storage event starts this again.
    if (!sameOrder(held.current, readShared())) return;
    takeTheirs();
    const { places, moves } = now.current;
    if (places === null || keptCounts(now.current, engineOn, known)) return;
    // The part of a chat with no row is not known yet.
    const chats = [...rows, ...withNewKeys(now.current, known)];
    const listed = new Set(chats.map((chat) => chat.id));
    const ids = withPins(now.current, known, rows).filter((id) => listed.has(id));
    replace(ownPlaces(ids, chats, places, { moved: sentChats(moves) }));
  }, [shown, engineOn, known, rows, takeTheirs, replace]);

  const order = React.useMemo(
    () => settled(shown, engineOn, known, rows, shown.moves),
    [shown, engineOn, known, rows],
  );

  const lastMove = React.useRef(0);
  const changeOrder = React.useCallback(
    (ids: string[], movedId: string) => {
      const number = ++lastMove.current;
      takeTheirs();
      // Each web chat stays under the chat that the user sees above it, also when that chat moves away.
      if (now.current.moves.length === 0)
        update(asShown(now.current, engineOn, rowsNow.current));
      const pinned = pinnedOf(ids, [...rowsNow.current, ...knownEngineChats()], now.current.pinned);
      const moves = [...now.current.moves, { number, ids, moved: [movedId], pinned }];
      if (!engineOn || !ids.some(isKnownEngineChat)) return keep(moves, newMark(), { moves: [] });
      update({ moves });
      send(number);
    },
    [engineOn, send, keep, takeTheirs, update],
  );
  return { order, changeOrder };
}
