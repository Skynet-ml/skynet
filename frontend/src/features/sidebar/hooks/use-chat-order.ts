import * as React from "react";
import { toast } from "react-toastify";
import { EngineError, engineCall } from "@/features/local-engine";
import {
  engineHasChats,
  isKnownEngineChat,
  knownEngineChats,
  onEngineChats,
} from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ownPlaces, withEngineOrder, withMove, type ChatMove, type ChatPlace, type OwnPlaces } from "../lib/chat-order";
import { readIdList, writeIdList } from "../lib/id-list";

// The place of each web chat, and of each chat while the engine is off, stays in this browser.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
/** Set when the engine has the order that this browser kept before the engine kept one. */
const ORDER_COPIED_KEY = "app.sidebar.chats.order_in_engine";
/** The id of the last move in this browser's order that the engine did not get. */
const ORDER_UNSENT_KEY = "app.sidebar.chats.order_unsent";
/** The places of the web chats between the engine's keys, from the time when the user saw them there. */
const ORDER_PLACES_KEY = "app.sidebar.chats.order_places";
const ORDER_LOCK = "app.sidebar.chats.order";
const NO_CHATS: readonly ChatSummary[] = [];

/** A move that waits for the engine's answer. */
interface Move extends ChatMove {
  number: number;
}

/** All that this window knows of the order. */
interface ChatOrder {
  /** The order that this browser keeps, without the open moves. */
  ids: readonly string[];
  /** The id of the last move in `ids` that the engine did not get; null when it has all. */
  unsent: string | null;
  copied: boolean;
  /** Empty while the engine's keys can all change. The next list of the engine gives the places again. */
  places: OwnPlaces;
  /** The engine's list that was there when a window saved `ids`. Until the next list, `ids` is newer. */
  savedAt: readonly ChatSummary[] | null;
  /** The open moves, oldest first. They show on top of `ids`. */
  moves: readonly Move[];
  /**
   * The moves in `ids` that a full storage did not take, so only this window has them.
   * Limit: a restart loses such a move if the engine did not get it.
   */
  unsaved: readonly ChatMove[];
}

const EMPTY: ChatOrder = { ids: [], unsent: null, copied: true, places: {}, savedAt: null, moves: [], unsaved: [] };

/** The order to show: the kept order with the engine's newer list, and with `moves`. */
function settled(
  { ids, unsent, copied, places, savedAt }: ChatOrder,
  engineOn: boolean,
  known: readonly ChatSummary[],
  rows: readonly ChatPlace[],
  moves: readonly ChatMove[],
): readonly string[] {
  const older = !engineOn || !copied || unsent !== null || savedAt === known;
  return older ? moves.reduce(withMove, ids) : withEngineOrder(ids, [...rows, ...known], places, moves);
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

function readPlaces(): OwnPlaces {
  const raw: unknown = JSON.parse(window.localStorage.getItem(ORDER_PLACES_KEY) ?? "{}");
  return Object.fromEntries(
    Object.entries(raw ?? {}).filter(([, place]) => typeof place?.key === "string" && Math.abs(place.side) === 1),
  );
}

/** What the windows of this browser share. */
function readShared(): { ids: string[]; unsent: string | null; places: OwnPlaces } {
  const ids = readIdList(CHAT_ORDER_KEY);
  try {
    return { ids, unsent: ids.length > 0 ? window.localStorage.getItem(ORDER_UNSENT_KEY) : null, places: readPlaces() };
  } catch {
    return { ids, unsent: null, places: {} };
  }
}

function writePlaces(places: OwnPlaces): void {
  try {
    window.localStorage.setItem(ORDER_PLACES_KEY, JSON.stringify(places));
  } catch {
    // The places stay for this visit only.
  }
}

function writeShared(ids: readonly string[], unsent: string | null, places: OwnPlaces): void {
  writeIdList(CHAT_ORDER_KEY, ids);
  writePlaces(places);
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

const samePlaces = (a: OwnPlaces, b: OwnPlaces) => JSON.stringify(a) === JSON.stringify(b);

type Shared = ReturnType<typeof readShared>;
const sameOrder = (a: Shared, b: Shared) => same(a.ids, b.ids) && a.unsent === b.unsent;
const sameShared = (a: Shared, b: Shared) => sameOrder(a, b) && samePlaces(a.places, b.places);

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
  const held = React.useRef<Shared>({ ids: [], unsent: null, places: {} });
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readShared();
    const { unsent, unsaved } = now.current;
    if (sameShared(before, theirs)) return;
    held.current = theirs;
    // The places of the other window do not hold the moves that only this window has.
    if (sameOrder(before, theirs)) return unsaved.length > 0 ? undefined : update({ places: theirs.places });
    update({
      ids: unsaved.reduce(withMove, theirs.ids as readonly string[]),
      // No other window has these moves, so no other window can end their mark.
      unsent: unsaved.length > 0 && unsent !== null ? unsent : theirs.unsent,
      places: unsaved.length > 0 ? {} : theirs.places,
      // The engine can have got this order after its list in this window.
      savedAt: knownEngineChats(),
    });
  }, [update]);
  /** Puts moves into the shared order. With `rekeyed`, each key of the engine can change. */
  const keep = React.useCallback(
    (added: readonly ChatMove[], unsent: string | null, change: Partial<ChatOrder>, rekeyed = false) => {
      const known = knownEngineChats();
      const ids = settled(now.current, engineHasChats(), known, rowsNow.current, added);
      const moved = new Set(added.flatMap((move) => move.moved));
      const places =
        rekeyed || unsent !== null ? {} : ownPlaces(ids, [...rowsNow.current, ...known], now.current.places, moved, true);
      writeShared(ids, unsent, places);
      held.current = readShared();
      const saved = same(held.current.ids, ids) && held.current.unsent === unsent;
      update({ ...change, ids, unsent, places, unsaved: saved ? [] : [...now.current.unsaved, ...added] });
    },
    [update],
  );
  React.useEffect(() => {
    held.current = readShared();
    const { ids, unsent, places } = held.current;
    update({ ids, unsent, places, copied: ids.length === 0 || isCopied() });
    const changed = (event: StorageEvent) => {
      if ([CHAT_ORDER_KEY, ORDER_UNSENT_KEY, ORDER_PLACES_KEY].includes(event.key ?? "")) takeTheirs();
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [takeTheirs, update]);

  const queue = React.useRef<Promise<void>>(Promise.resolve());
  /** One call after the other: the engine works out each move from the one before. */
  const inTurn = React.useCallback((work: () => Promise<void>) => {
    // A plain http page has no locks, so there each window has its own queue. Limit: if two windows
    // call at the same time, an unsent list that the engine gets last can undo the other window's move.
    if (navigator.locks) void navigator.locks.request(ORDER_LOCK, work);
    else queue.current = queue.current.then(work);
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
        const sent = settled(now.current, engineHasChats(), knownEngineChats(), rowsNow.current, before).filter(isKnownEngineChat);
        const moved = before.flatMap((move) => move.moved);
        // The engine gives all chats new keys for more than one move, and for a pinned chat with no own key ("~").
        const rekeyed =
          whole ||
          moved.length > 1 ||
          knownEngineChats().some(({ id, orderKey }) => orderKey?.startsWith("~") && sent.includes(id));
        // A list with the new keys can come before the answer, so until then each window shows its kept order.
        const marked = rekeyed && mark === null;
        if (marked) {
          keep([], newMark(), {});
          mark = now.current.unsent;
          sharedMark = held.current.unsent;
        }
        let failed: "refused" | "no answer" | null = null;
        try {
          await (whole
            ? engineCall("organise", "setOrder", sent)
            : engineCall("organise", "setOrder", sent, moved.filter(isKnownEngineChat)));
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
          keep([], marked && now.current.unsent === mark ? null : now.current.unsent, {}, marked);
          update({
            moves: next ? [{ ...next, moved: [...new Set([...moved, ...next.moved])] }, ...later] : [],
          });
          if (!next) toast.error(msg("organise_chats.change_failed"));
          return;
        }
        // A new mark is a move that came during the call, so the list goes again.
        const ended = now.current.unsent === mark && held.current.unsent === sharedMark;
        const change = failed ? { moves } : { moves, copied: true, savedAt: knownEngineChats() };
        keep(after, ended ? null : now.current.unsent, change, rekeyed);
        if (failed) toast.error(msg("organise_chats.change_failed"));
      });
    },
    [inTurn, keep, takeTheirs, update],
  );

  const { ids: stored, unsent, copied } = shown;
  const copying = React.useRef(false);
  /** The list that was there when the engine got the old order. Its keys are not those of that order. */
  const copiedAt = React.useRef<readonly ChatSummary[] | null>(null);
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
        if (!isCopied()) await engineCall("organise", "adoptOrder", ids);
        noteCopied();
        // An open move was made on this browser's order, so that one stays until the engine's next list.
        const { moves, savedAt } = now.current;
        copiedAt.current = knownEngineChats();
        update({ copied: true, savedAt: moves.length > 0 ? knownEngineChats() : savedAt });
        takeTheirs();
      } catch {
        // The next list of the engine tries again. Until then the browser's order shows.
      } finally {
        copying.current = false;
      }
    });
  }, [copied, unsent, engineOn, known, stored, send, inTurn, takeTheirs, update]);

  // Each place stays from the first list on, so a later change of the chat above does not count.
  React.useEffect(() => {
    if (!engineOn || known === copiedAt.current) return;
    // Another window changed the order: its storage event starts this again.
    if (!sameOrder(held.current, readShared())) return;
    takeTheirs();
    const { ids, unsent, copied, places, savedAt, moves, unsaved } = now.current;
    if (!copied || unsent !== null || savedAt === known) return;
    // The part of a chat with no row is not known yet.
    const listed = new Set([...rows, ...known].map((chat) => chat.id));
    const moved = new Set(moves.flatMap((move) => move.moved));
    const next = ownPlaces(ids.filter((id) => listed.has(id)), [...rows, ...known], places, moved);
    if (samePlaces(next, places)) return;
    // With moves that only this window has, the places are not those of the shared order.
    if (unsaved.length === 0) {
      writePlaces(next);
      held.current = readShared();
    }
    update({ places: next });
  }, [shown, engineOn, known, rows, takeTheirs, update]);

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
