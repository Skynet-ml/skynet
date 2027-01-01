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
import { movedIds, withEngineOrder, withTheirMoves } from "../lib/chat-order";
import { readIdList, writeIdList } from "../lib/id-list";

// The place of each web chat, and of each chat while the engine is off, stays in this browser.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
/** Set when the engine has the order that this browser kept before the engine kept one. */
const ORDER_COPIED_KEY = "app.sidebar.chats.order_in_engine";
/** Set when this browser holds a move that the engine did not get, because it did not answer. */
const ORDER_UNSENT_KEY = "app.sidebar.chats.order_unsent";
const NO_CHATS: readonly ChatSummary[] = [];

/** A move that waits for the engine's answer. */
interface Move {
  number: number;
  /** The whole order after the move. */
  ids: readonly string[];
  /** The engine's chats that moved. */
  moved: readonly string[];
}

/** All that this window knows of the order. */
interface ChatOrder {
  /** The order that this browser keeps. The storage has it too, when it is not full. */
  ids: readonly string[];
  /** The engine still has to get `ids`. */
  unsent: boolean;
  copied: boolean;
  /** The engine's list that was there when it saved `ids`. Until the next list, `ids` is newer. */
  savedAt: readonly ChatSummary[] | null;
  /** The open moves, oldest first. The newest one shows. */
  moves: readonly Move[];
}

const EMPTY: ChatOrder = { ids: [], unsent: false, copied: true, savedAt: null, moves: [] };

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

function isUnsent(): boolean {
  try {
    return window.localStorage.getItem(ORDER_UNSENT_KEY) !== null;
  } catch {
    return false;
  }
}

/** What the windows of this browser share. */
function readShared(): { ids: string[]; unsent: boolean } {
  const ids = readIdList(CHAT_ORDER_KEY);
  return { ids, unsent: ids.length > 0 && isUnsent() };
}

function writeShared(ids: readonly string[], unsent: boolean): void {
  writeIdList(CHAT_ORDER_KEY, ids);
  try {
    if (!unsent) window.localStorage.removeItem(ORDER_UNSENT_KEY);
    // With a full storage the old list is still there, and the mark is not about that one.
    else if (same(readIdList(CHAT_ORDER_KEY), ids)) window.localStorage.setItem(ORDER_UNSENT_KEY, "1");
  } catch {
    // The move still goes to the engine in this visit.
  }
}

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((id, index) => id === b[index]);

/** Whether `ids` has the chats of `sent` in the same order. */
const holds = (ids: readonly string[], sent: readonly string[]) =>
  same(
    ids.filter((id) => sent.includes(id)),
    sent,
  );

const noAnswer = (error: unknown) => error instanceof EngineError && error.code === "disconnected";

/**
 * The manual order of the chats. The engine keeps the order of its own chats; this browser
 * keeps where the web chats are between them, and all of it while the engine is off.
 *
 * The windows share the order and its unsent mark. Each window takes the moves of the others
 * before and after each call, and the mark ends only when the engine has the list as it is then.
 */
export function useChatOrder(): { order: readonly string[]; changeOrder: (ids: string[]) => void } {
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
  const held = React.useRef<ReturnType<typeof readShared>>({ ids: [], unsent: false });
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readShared();
    if (same(before.ids, theirs.ids) && before.unsent === theirs.unsent) return;
    held.current = theirs;
    const merged = (ids: readonly string[]) => withTheirMoves(ids, before.ids, theirs.ids);
    const { ids, unsent, moves } = now.current;
    update({
      ids: merged(ids),
      unsent: before.unsent === theirs.unsent ? unsent : theirs.unsent,
      moves: moves.map((move) => ({ ...move, ids: merged(move.ids) })),
    });
  }, [update]);
  const keep = React.useCallback(
    (ids: readonly string[], unsent: boolean, change: Partial<ChatOrder> = {}) => {
      writeShared(ids, unsent);
      held.current = readShared();
      update({ ...change, ids, unsent });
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

  /** The calls go one after the other: the engine works out each move from the one before. */
  const calls = React.useRef<Promise<void>>(Promise.resolve());
  /** Sends an open move, or with null the order that the engine did not get. */
  const send = React.useCallback(
    (number: number | null) => {
      const find = () =>
        number === null ? now.current : now.current.moves.find((move) => move.number === number);
      calls.current = calls.current.then(async () => {
        takeTheirs();
        const before = find();
        if (!before || (number === null && !now.current.unsent)) return;
        // The engine puts only the moved chats in their new places, so the move of another window
        // stays. While the engine does not have the old order, or a move that waits in this browser,
        // the whole list goes: it holds them.
        const whole = now.current.unsent || !isCopied();
        const sent = before.ids.filter(isKnownEngineChat);
        const moved = "moved" in before ? before.moved : [];
        let failed: "refused" | "no answer" | null = null;
        try {
          await (whole
            ? engineCall("organise", "setOrder", sent)
            : engineCall("organise", "setOrder", sent, moved));
          noteCopied();
          update({ copied: true });
        } catch (error) {
          failed = noAnswer(error) ? "no answer" : "refused";
        }
        takeTheirs();
        const after = find();
        // A newer move with the engine off holds this one, and goes to the engine later.
        if (!after) return;
        const moves = now.current.moves.filter((move) => move.number !== number);
        if (failed === "no answer") {
          if (number !== null) keep(after.ids, true, { moves });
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
        const unsent = whole ? !holds(after.ids, sent) : now.current.unsent;
        keep(after.ids, unsent, failed ? { moves } : { moves, savedAt: knownEngineChats() });
        if (failed) toast.error(msg("organise_chats.change_failed"));
      });
    },
    [keep, takeTheirs, update],
  );

  const { ids: stored, unsent, copied, savedAt, moves } = shown;
  const copying = React.useRef(false);
  React.useEffect(() => {
    if ((copied && !unsent) || !engineOn) return;
    const places = new Map(known.map((chat) => [chat.id, chat]));
    const ids = stored.filter((id) => typeof places.get(id)?.orderKey === "string");
    if (ids.length === 0) return;
    // A move that the engine did not get goes to it with its next list.
    if (unsent) return send(null);
    if (copying.current) return;
    copying.current = true;
    // In turn with the moves: a late copy of the old order must not go over a move.
    calls.current = calls.current
      .then(async () => {
        // A move before this one in the queue, or another window, took the order to the engine.
        if (isCopied()) return update({ copied: true });
        await engineCall("organise", "adoptOrder", ids);
        noteCopied();
        takeTheirs();
        update({ copied: true });
        // A move with the engine off during the copy.
        if (!holds(now.current.ids, ids)) keep(now.current.ids, true);
      })
      // The next list of the engine tries again. Until then the browser's order shows.
      .catch(() => {})
      .finally(() => {
        copying.current = false;
      });
  }, [copied, unsent, engineOn, known, stored, send, keep, takeTheirs, update]);

  const order = React.useMemo(() => {
    const open = moves.at(-1);
    if (open) return open.ids;
    return engineOn && copied && !unsent && savedAt !== known ? withEngineOrder(stored, known) : stored;
  }, [moves, savedAt, known, engineOn, copied, unsent, stored]);

  const lastMove = React.useRef(0);
  const changeOrder = React.useCallback(
    (ids: string[]) => {
      const number = ++lastMove.current;
      const moved = movedIds(order, ids).filter(isKnownEngineChat);
      update({ moves: [...now.current.moves, { number, ids, moved }] });
      takeTheirs();
      if (engineOn && ids.some(isKnownEngineChat)) return send(number);
      const { moves: open, unsent: waits, copied: has } = now.current;
      // `adoptOrder` takes an order that the engine never had.
      keep(open.at(-1)!.ids, waits || open.length > 1 || (!engineOn && (has || isCopied())), { moves: [] });
    },
    [engineOn, order, send, keep, takeTheirs, update],
  );
  return { order, changeOrder };
}
