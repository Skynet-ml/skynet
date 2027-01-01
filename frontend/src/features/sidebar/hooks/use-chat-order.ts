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
import { withEngineOrder, withMove, type ChatMove } from "../lib/chat-order";
import { readIdList, writeIdList } from "../lib/id-list";

// The place of each web chat, and of each chat while the engine is off, stays in this browser.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
/** Set when the engine has the order that this browser kept before the engine kept one. */
const ORDER_COPIED_KEY = "app.sidebar.chats.order_in_engine";
/** The id of the last move in this browser's order that the engine did not get. */
const ORDER_UNSENT_KEY = "app.sidebar.chats.order_unsent";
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

const EMPTY: ChatOrder = { ids: [], unsent: null, copied: true, savedAt: null, moves: [], unsaved: [] };

/** The kept order with the places that the engine's newer list gives, and then with `moves`. */
function settled(
  { ids, unsent, copied, savedAt }: ChatOrder,
  engineOn: boolean,
  known: readonly ChatSummary[],
  moves: readonly ChatMove[],
): readonly string[] {
  if (!engineOn || !copied || unsent !== null || savedAt === known) return moves.reduce(withMove, ids);
  // The list can come before the answer to a move. Then it holds that move, and the web chats must
  // not change their places for it.
  let own = ids;
  for (let held = 0; held <= moves.length; held += 1) {
    if (same(withEngineOrder(own, known), own)) return moves.slice(held).reduce(withMove, own);
    if (held < moves.length) own = withMove(own, moves[held]!);
  }
  return moves.reduce<readonly string[]>(withMove, withEngineOrder(ids, known));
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

/** What the windows of this browser share. */
function readShared(): { ids: string[]; unsent: string | null } {
  const ids = readIdList(CHAT_ORDER_KEY);
  try {
    return { ids, unsent: ids.length > 0 ? window.localStorage.getItem(ORDER_UNSENT_KEY) : null };
  } catch {
    return { ids, unsent: null };
  }
}

function writeShared(ids: readonly string[], unsent: string | null): void {
  writeIdList(CHAT_ORDER_KEY, ids);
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

const noAnswer = (error: unknown) => error instanceof EngineError && error.code === "disconnected";

/**
 * The manual order of the chats. The engine keeps the order of its own chats; this browser
 * keeps where the web chats are between them, and all of it while the engine is off.
 *
 * The windows share the order and its unsent mark. One call goes at a time for all windows, and
 * each window reads the shared order before and after it, and puts only its own moves into it.
 * The mark has a new id for each move, so a call ends only the mark that was there when it started.
 * Limit: a window that closes during an open call loses that move if the engine did not get it.
 */
export function useChatOrder(): { order: readonly string[]; changeOrder: (ids: string[], movedId: string) => void } {
  const engineOn = React.useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const known = React.useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  // The stored order loads after the first paint, so server and client markup match.
  const [shown, setShown] = React.useState(EMPTY);
  const now = React.useRef(EMPTY);
  const update = React.useCallback((change: Partial<ChatOrder>) => {
    now.current = { ...now.current, ...change };
    setShown(now.current);
  }, []);
  /** The storage as this window last read or wrote it. A difference is a move of another window. */
  const held = React.useRef<ReturnType<typeof readShared>>({ ids: [], unsent: null });
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readShared();
    if (same(before.ids, theirs.ids) && before.unsent === theirs.unsent) return;
    held.current = theirs;
    const { unsent, unsaved } = now.current;
    update({
      ids: unsaved.reduce(withMove, theirs.ids as readonly string[]),
      // No other window has these moves, so no other window can end their mark.
      unsent: unsaved.length > 0 && unsent !== null ? unsent : theirs.unsent,
      // The engine can have got this order after its list in this window.
      savedAt: knownEngineChats(),
    });
  }, [update]);
  /** Puts moves into the shared order. */
  const keep = React.useCallback(
    (added: readonly ChatMove[], unsent: string | null, change: Partial<ChatOrder>) => {
      const ids = settled(now.current, engineHasChats(), knownEngineChats(), added);
      writeShared(ids, unsent);
      held.current = readShared();
      const saved = same(held.current.ids, ids) && held.current.unsent === unsent;
      update({ ...change, ids, unsent, unsaved: saved ? [] : [...now.current.unsaved, ...added] });
    },
    [update],
  );
  React.useEffect(() => {
    held.current = readShared();
    const { ids, unsent } = held.current;
    update({ ids, unsent, copied: ids.length === 0 || isCopied() });
    const changed = (event: StorageEvent) => {
      if (event.key === CHAT_ORDER_KEY || event.key === ORDER_UNSENT_KEY) takeTheirs();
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
        const mark = now.current.unsent;
        const sharedMark = held.current.unsent;
        const whole = mark !== null || !isCopied();
        const sent = settled(now.current, engineHasChats(), knownEngineChats(), before).filter(isKnownEngineChat);
        const moved = before.flatMap((move) => move.moved);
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
          update({
            moves: next ? [{ ...next, moved: [...new Set([...moved, ...next.moved])] }, ...later] : [],
          });
          if (!next) toast.error(msg("organise_chats.change_failed"));
          return;
        }
        // A new mark is a move that came during the call, so the list goes again.
        const ended = now.current.unsent === mark && held.current.unsent === sharedMark;
        keep(after, ended ? null : now.current.unsent, failed ? { moves } : { moves, copied: true, savedAt: knownEngineChats() });
        if (failed) toast.error(msg("organise_chats.change_failed"));
      });
    },
    [inTurn, keep, takeTheirs, update],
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
        if (!isCopied()) await engineCall("organise", "adoptOrder", ids);
        noteCopied();
        // An open move was made on this browser's order, so that one stays until the engine's next list.
        const { moves, savedAt } = now.current;
        update({ copied: true, savedAt: moves.length > 0 ? knownEngineChats() : savedAt });
        takeTheirs();
      } catch {
        // The next list of the engine tries again. Until then the browser's order shows.
      } finally {
        copying.current = false;
      }
    });
  }, [copied, unsent, engineOn, known, stored, send, inTurn, takeTheirs, update]);

  const order = React.useMemo(
    () => settled(shown, engineOn, known, shown.moves),
    [shown, engineOn, known],
  );

  const lastMove = React.useRef(0);
  const changeOrder = React.useCallback(
    (ids: string[], movedId: string) => {
      const number = ++lastMove.current;
      takeTheirs();
      const moves = [...now.current.moves, { number, ids, moved: [movedId] }];
      if (!engineOn || !ids.some(isKnownEngineChat)) return keep(moves, newMark(), { moves: [] });
      update({ moves });
      send(number);
    },
    [engineOn, order, send, keep, takeTheirs, update],
  );
  return { order, changeOrder };
}
