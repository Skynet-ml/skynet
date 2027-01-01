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
  withEngineOrder,
  withMove,
  withoutPlaces,
  type ChatMove,
  type ChatPlace,
  type OwnPlaces,
} from "../lib/chat-order";
import { readIdList, writeIdList } from "../lib/id-list";

// The place of each web chat, and of each chat while the engine is off, stays in this browser.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
/** Set when the engine has the order that this browser kept before the engine kept one. */
const ORDER_COPIED_KEY = "app.sidebar.chats.order_in_engine";
/** The id of the last move in this browser's order that the engine did not get. */
const ORDER_UNSENT_KEY = "app.sidebar.chats.order_unsent";
/** The places of the web chats between the engine's keys, from the time when the user saw them there. */
const ORDER_PLACES_KEY = "app.sidebar.chats.order_places";
/** The keys that the engine gave in its last answers, for a window that does not have its next list yet. */
const ORDER_KEYS_KEY = "app.sidebar.chats.order_keys";
const ORDER_LOCK = "app.sidebar.chats.order";
const NO_CHATS: readonly ChatSummary[] = [];
/** The old keys of a chat that count as older than its new key. */
const OLD_KEYS = 5;

/** A move that waits for the engine's answer. */
interface Move extends ChatMove {
  number: number;
}

/** The key of a chat from the engine's answer, and the keys that it had before. With another key, the list is newer. */
type NewKeys = Readonly<Record<string, { key: string; was: ReadonlyArray<string | null> }>>;

/** All that this window knows of the order. */
interface ChatOrder {
  /** The order that this browser keeps, without the open moves. */
  ids: readonly string[];
  /** The id of the last move in `ids` that the engine did not get; null when it has all. */
  unsent: string | null;
  copied: boolean;
  /** Empty while the engine's keys can all change. */
  places: OwnPlaces;
  newKeys: NewKeys;
  /** The engine's list that was there when `newKeys` came. They count only until the next list. */
  list: readonly ChatSummary[] | null;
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
  list: null,
  moves: [],
  unsaved: [],
};

/** The engine's chats, with the keys of its last answer until its next list. */
function withNewKeys({ newKeys, list }: ChatOrder, known: readonly ChatSummary[]): readonly ChatSummary[] {
  if (list !== known) return known;
  return known.map((chat) => {
    const change = newKeys[chat.id];
    return change?.was.includes(chat.orderKey ?? null) ? { ...chat, orderKey: change.key } : chat;
  });
}

/** The order to show: the kept order with the engine's order, and with `moves`. */
function settled(
  state: ChatOrder,
  engineOn: boolean,
  known: readonly ChatSummary[],
  rows: readonly ChatPlace[],
  moves: readonly ChatMove[],
): readonly string[] {
  const { ids, unsent, copied, places } = state;
  if (!engineOn || !copied || unsent !== null) return moves.reduce(withMove, ids);
  return withEngineOrder(ids, [...rows, ...withNewKeys(state, known)], places, moves);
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

/** The entries of a stored object that pass `test`. */
function readEntries<T>(key: string, test: (value: Partial<T>) => boolean): Readonly<Record<string, T>> {
  try {
    const raw = JSON.parse(readStored(key) ?? "{}") as Record<string, T | null> | null;
    return Object.fromEntries(
      Object.entries(raw ?? {}).filter((entry): entry is [string, T] => entry[1] !== null && test(entry[1])),
    );
  } catch {
    return {};
  }
}

interface Shared {
  ids: string[];
  unsent: string | null;
  places: OwnPlaces;
  newKeys: NewKeys;
}

/** What the windows of this browser share. */
function readShared(): Shared {
  const ids = readIdList(CHAT_ORDER_KEY);
  return {
    ids,
    unsent: ids.length > 0 ? readStored(ORDER_UNSENT_KEY) : null,
    places: readEntries(ORDER_PLACES_KEY, ({ key, id }) => typeof key === "string" && typeof id === "string"),
    newKeys: readEntries(ORDER_KEYS_KEY, ({ key, was }) => typeof key === "string" && Array.isArray(was)),
  };
}

function writeJson(key: string, value: OwnPlaces | NewKeys): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // The value stays for this visit only.
  }
}

function writeShared(ids: readonly string[], unsent: string | null, places: OwnPlaces, newKeys: NewKeys): void {
  writeIdList(CHAT_ORDER_KEY, ids);
  writeJson(ORDER_PLACES_KEY, places);
  writeJson(ORDER_KEYS_KEY, newKeys);
  try {
    if (unsent === null) window.localStorage.removeItem(ORDER_UNSENT_KEY);
    // With a full storage the old list is still there, and the mark is not about that one.
    else if (same(readIdList(CHAT_ORDER_KEY), ids)) window.localStorage.setItem(ORDER_UNSENT_KEY, unsent);
  } catch {
    // The move still goes to the engine in this visit.
  }
}

/** `crypto.randomUUID` is not there on a plain http page. */
const newMark = () => `${Date.now()}-${Math.random()}`;

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((id, index) => id === b[index]);

const sameJson = (a: OwnPlaces | NewKeys, b: OwnPlaces | NewKeys) => JSON.stringify(a) === JSON.stringify(b);

const sameOrder = (a: Shared, b: Shared) => same(a.ids, b.ids) && a.unsent === b.unsent;
const sameShared = (a: Shared, b: Shared) => sameOrder(a, b) && sameJson(a.places, b.places) && sameJson(a.newKeys, b.newKeys);

const noAnswer = (error: unknown) => error instanceof EngineError && error.code === "disconnected";

/**
 * The manual order of the chats. The engine keeps the order of its own chats; this browser
 * keeps where the web chats are between them, and all of it while the engine is off.
 *
 * The windows share the order and its unsent mark. One call goes at a time for all windows, and
 * each window reads the shared order before and after it, and puts only its own moves into it.
 * The mark has a new id for each move, so a call ends only the mark that was there when it started.
 * `rows` tells which web chats are pinned.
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
  const held = React.useRef<Shared>({ ids: [], unsent: null, places: {}, newKeys: {} });
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readShared();
    const { unsent, unsaved, newKeys } = now.current;
    if (sameShared(before, theirs)) return;
    held.current = theirs;
    if (!now.current.copied && isCopied()) update({ copied: true });
    if (!sameJson(before.newKeys, theirs.newKeys))
      update({
        newKeys: unsaved.length > 0 ? { ...newKeys, ...theirs.newKeys } : theirs.newKeys,
        list: knownEngineChats(),
      });
    // The places of the other window do not hold the moves that only this window has.
    if (sameOrder(before, theirs)) return unsaved.length > 0 ? undefined : update({ places: theirs.places });
    update({
      ids: unsaved.reduce(withMove, theirs.ids as readonly string[]),
      // No other window has these moves, so no other window can end their mark.
      unsent: unsaved.length > 0 && unsent !== null ? unsent : theirs.unsent,
      places: unsaved.length > 0 ? {} : theirs.places,
    });
  }, [update]);
  /** Puts moves into the shared order. `answer` is what the engine said about them. */
  const keep = React.useCallback(
    (added: readonly ChatMove[], unsent: string | null, change: Partial<ChatOrder>, answer?: ChatOrderKeys) => {
      const known = knownEngineChats();
      // After new keys for all chats, no old place is right: the order of before the call gives the places.
      const ids = answer?.rewritten
        ? added.reduce(withMove, now.current.ids)
        : settled({ ...now.current, ...change }, engineHasChats(), known, rowsNow.current, added);
      const next = { ...now.current, ...change };
      const own = answer?.rewritten || unsent !== null ? {} : next.places;
      const chats = [...rowsNow.current, ...withNewKeys(next, known)];
      const listed = new Set(chats.map((chat) => chat.id));
      const moved = new Set(next.moves.flatMap((move) => move.moved));
      // With the engine off, the chats that moved get their new places from `ids` with its next list.
      const places = !engineHasChats()
        ? withoutPlaces(own, (id) => added.some((move) => move.moved.includes(id)))
        : unsent !== null
          ? own
          : ownPlaces(ids.filter((id) => listed.has(id)), chats, own, { moved, seen: true });
      writeShared(ids, unsent, places, next.newKeys);
      held.current = readShared();
      const saved = same(held.current.ids, ids) && held.current.unsent === unsent;
      update({ ...change, ids, unsent, places, unsaved: saved ? [] : [...now.current.unsaved, ...added] });
    },
    [update],
  );
  /** Puts new places into the storage too. */
  const replace = React.useCallback(
    (places: OwnPlaces) => {
      if (sameJson(places, now.current.places)) return;
      // With moves that only this window has, the places are not those of the shared order.
      if (now.current.unsaved.length === 0) {
        writeJson(ORDER_PLACES_KEY, places);
        held.current = readShared();
      }
      update({ places });
    },
    [update],
  );
  React.useEffect(() => {
    held.current = readShared();
    const { ids, unsent, places, newKeys } = held.current;
    // The first list of the engine has the new keys, so they do not count here.
    update({ ids, unsent, places, newKeys, copied: ids.length === 0 || isCopied() });
    const changed = (event: StorageEvent) => {
      if ([CHAT_ORDER_KEY, ORDER_UNSENT_KEY, ORDER_PLACES_KEY, ORDER_KEYS_KEY].includes(event.key ?? "")) takeTheirs();
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [takeTheirs, update]);
  // A chat that is only missing from a list keeps its places: the list can be a part, or still load.
  React.useEffect(
    () =>
      onChatDeleting(() => {
        takeTheirs();
        replace(withoutPlaces(now.current.places, isChatDeleted));
      }),
    [takeTheirs, replace],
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
    const listed = new Map(knownEngineChats().map(({ id, orderKey }) => [id, orderKey ?? null]));
    const answer = await engineCall<ChatOrderKeys>("organise", method, ...args);
    const { newKeys: before } = now.current;
    const newKeys = { ...before };
    for (const [id, key] of Object.entries(answer.keys)) {
      const old = before[id];
      const was = listed.get(id) ?? null;
      if (!old && was === key) continue;
      newKeys[id] = { key, was: [...new Set([...(old ? [...old.was, old.key] : []), was])].slice(-OLD_KEYS) };
    }
    return { answer, change: { newKeys, list: knownEngineChats(), copied: true } };
  }, []);
  /** Sends an open move, or with null the order that the engine did not get. */
  const send = React.useCallback(
    (number: number | null) => {
      const find = () => now.current.moves.filter((move) => move.number === number);
      inTurn(async () => {
        takeTheirs();
        const before = find();
        if (before.length === 0 && (number !== null || now.current.unsent === null)) return;
        // The engine puts only the moved chats in their new places, so the move of another window
        // stays. While the engine does not have the old order, or a move that waits in this browser,
        // the whole list goes: it holds them.
        let mark = now.current.unsent;
        let sharedMark = held.current.unsent;
        const whole = mark !== null || !isCopied();
        // T3 can give all chats new keys. Then this order gives the new places of the web chats.
        update({ ids: settled(now.current, engineHasChats(), knownEngineChats(), rowsNow.current, []) });
        const sent = before.reduce<readonly string[]>(withMove, now.current.ids).filter(isKnownEngineChat);
        const moved = before.flatMap((move) => move.moved);
        // T3 probably gives all chats new keys for more than one move, for a pinned chat with no own key ("~"),
        // and between equal keys. Its answer tells if it did.
        const keys = withNewKeys(now.current, knownEngineChats()).flatMap(({ id, pinned, orderKey }) =>
          orderKey && sent.includes(id) ? [`${pinned} ${orderKey}`] : [],
        );
        const rewrite =
          whole || moved.length > 1 || keys.some((key) => key.startsWith("true ~")) || new Set(keys).size < keys.length;
        // A list with the new keys can come before the answer, so until then each window shows its kept order.
        const marked = rewrite && mark === null;
        if (marked) {
          keep([], newMark(), {});
          mark = now.current.unsent;
          sharedMark = held.current.unsent;
        }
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
          if (number !== null) keep(after, newMark(), { moves });
          return;
        }
        if (failed === "refused" && number !== null) {
          // The order of the next move holds this one too, so the engine gets its chats with that move.
          const [next, ...later] = moves;
          // The windows share the order that this move started from, without the mark of this call.
          keep([], marked && now.current.unsent === mark ? null : now.current.unsent, {});
          update({
            moves: next ? [{ ...next, moved: [...new Set([...moved, ...next.moved])] }, ...later] : [],
          });
          if (!next) toast.error(msg("organise_chats.change_failed"));
          return;
        }
        // A new mark is a move that came during the call, so the list goes again.
        const ended = now.current.unsent === mark && held.current.unsent === sharedMark;
        keep(after, ended ? null : now.current.unsent, { ...done?.change, moves }, done?.answer);
        if (failed) toast.error(msg("organise_chats.change_failed"));
      });
    },
    [call, inTurn, keep, takeTheirs, update],
  );

  const { ids: stored, unsent, copied } = shown;
  const copying = React.useRef(false);
  React.useEffect(() => {
    if ((copied && unsent === null) || !engineOn) return;
    const places = new Map(known.map((chat) => [chat.id, chat]));
    const ids = stored.filter((id) => typeof places.get(id)?.orderKey === "string");
    if (ids.length === 0) return;
    // A move that the engine did not get goes to it with its next list.
    if (unsent !== null) return send(null);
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
  }, [copied, unsent, engineOn, known, stored, send, call, keep, inTurn, takeTheirs, update]);

  // Each place stays from the first list on, so a later change of the chat above does not count.
  React.useEffect(() => {
    if (!engineOn) return;
    // Another window changed the order: its storage event starts this again.
    if (!sameOrder(held.current, readShared())) return;
    takeTheirs();
    const { ids, unsent, copied, places, moves } = now.current;
    if (!copied || unsent !== null) return;
    // The part of a chat with no row is not known yet.
    const chats = [...rows, ...withNewKeys(now.current, known)];
    const listed = new Set(chats.map((chat) => chat.id));
    const moved = new Set(moves.flatMap((move) => move.moved));
    replace(ownPlaces(ids.filter((id) => listed.has(id)), chats, places, { moved }));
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
        update({ ids: settled(now.current, engineOn, knownEngineChats(), rowsNow.current, []) });
      const moves = [...now.current.moves, { number, ids, moved: [movedId] }];
      if (!engineOn || !ids.some(isKnownEngineChat)) return keep(moves, newMark(), { moves: [] });
      update({ moves });
      send(number);
    },
    [engineOn, send, keep, takeTheirs, update],
  );
  return { order, changeOrder };
}
