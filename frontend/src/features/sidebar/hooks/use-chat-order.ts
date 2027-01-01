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

/** A move that the engine's list does not show yet. */
interface Move {
  /** A later move has a higher number. */
  number: number;
  ids: string[];
  /** The list that was there when the engine saved the move; null while it saves. */
  savedAt: readonly ChatSummary[] | null;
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

function isUnsent(): boolean {
  try {
    return window.localStorage.getItem(ORDER_UNSENT_KEY) !== null;
  } catch {
    return false;
  }
}

function noteUnsent(unsent: boolean): void {
  try {
    if (unsent) window.localStorage.setItem(ORDER_UNSENT_KEY, "1");
    else window.localStorage.removeItem(ORDER_UNSENT_KEY);
  } catch {
    // The move still goes to the engine in this visit.
  }
}

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((id, index) => id === b[index]);

const noAnswer = (error: unknown) => error instanceof EngineError && error.code === "disconnected";

/**
 * The manual order of the chats. The engine keeps the order of its own chats; this browser
 * keeps where the web chats are between them, and all of it while the engine is off.
 */
export function useChatOrder(): { order: readonly string[]; changeOrder: (ids: string[]) => void } {
  const engineOn = React.useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const known = React.useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  // The stored order loads after the first paint, so server and client markup match.
  const [stored, setStored] = React.useState<string[]>([]);
  const [copied, setCopied] = React.useState(true);
  const [unsent, setUnsent] = React.useState(false);
  /** The number of the move that this browser holds, and whether the engine still has to get it. */
  const kept = React.useRef({ number: 0, unsent: false });
  const setSent = React.useCallback((number: number, sent: boolean) => {
    kept.current = { number, unsent: !sent };
    setUnsent(!sent);
    noteUnsent(!sent);
  }, []);
  /** The stored list as this window last read or wrote it. A difference is a move of another window. */
  const held = React.useRef<string[]>([]);
  /** The moves that wait for an answer, by number: the whole order, and the engine's chats that moved. */
  const waiting = React.useRef(new Map<number, { ids: string[]; moved: string[] }>());
  const [move, setMove] = React.useState<Move | null>(null);
  const lastMove = React.useRef(0);
  /** The last move that the engine saved. It shows again when a later one fails. */
  const savedMove = React.useRef<Move | null>(null);
  const saves = React.useRef<Promise<void>>(Promise.resolve());
  /** Takes the moves that another window saved into each list that this window holds. */
  const takeTheirs = React.useCallback(() => {
    const before = held.current;
    const theirs = readIdList(CHAT_ORDER_KEY);
    if (same(before, theirs)) return;
    held.current = theirs;
    const merged = (ids: readonly string[]) => withTheirMoves(ids, before, theirs);
    for (const wait of waiting.current.values()) wait.ids = merged(wait.ids);
    if (savedMove.current) savedMove.current = { ...savedMove.current, ids: merged(savedMove.current.ids) };
    setStored(theirs);
    setMove((now) => now && { ...now, ids: merged(now.ids) });
  }, []);
  React.useEffect(() => {
    const changed = (event: StorageEvent) => {
      if (event.key === CHAT_ORDER_KEY) takeTheirs();
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [takeTheirs]);
  React.useEffect(() => {
    const ids = readIdList(CHAT_ORDER_KEY);
    held.current = ids;
    setStored(ids);
    setCopied(ids.length === 0 || isCopied());
    const waits = ids.length > 0 && isUnsent();
    kept.current = { number: 0, unsent: waits };
    setUnsent(waits);
  }, []);

  const copying = React.useRef(false);
  React.useEffect(() => {
    if (copied || unsent || copying.current || !engineOn) return;
    const places = new Map(known.map((chat) => [chat.id, chat]));
    const ids = stored.filter((id) => typeof places.get(id)?.orderKey === "string");
    if (ids.length === 0) return;
    copying.current = true;
    // In turn with the moves: a late copy of the old order must not go over a move.
    saves.current = saves.current
      .then(async () => {
        if (!isCopied()) await engineCall("organise", "adoptOrder", ids);
        noteCopied();
        setCopied(true);
      })
      // The next list of the engine tries again. Until then the browser's order shows.
      .catch(() => {})
      .finally(() => {
        copying.current = false;
      });
  }, [copied, unsent, engineOn, known, stored]);

  const order = React.useMemo(() => {
    if (move && (move.savedAt === null || move.savedAt === known)) return move.ids;
    return engineOn && copied && !unsent ? withEngineOrder(stored, known) : stored;
  }, [move, known, engineOn, copied, unsent, stored]);

  // A move that the engine did not get goes to it with its next list.
  React.useEffect(() => {
    if (!unsent || !engineOn) return;
    const places = new Map(known.map((chat) => [chat.id, chat]));
    const engineIds = stored.filter((id) => typeof places.get(id)?.orderKey === "string");
    if (engineIds.length === 0) return;
    const { number } = kept.current;
    saves.current = saves.current.then(async () => {
      const waits = () => kept.current.number === number;
      if (!waits() || !kept.current.unsent) return;
      takeTheirs();
      const sent = held.current.length > 0 ? held.current : stored;
      try {
        await engineCall("organise", "setOrder", sent.filter(isKnownEngineChat));
      } catch (error) {
        if (noAnswer(error) || !waits()) return;
        setSent(number, true);
        toast.error(msg("organise_chats.change_failed"));
        return;
      }
      noteCopied();
      setCopied(true);
      if (!waits()) return;
      setSent(number, true);
      const done: Move = { number, ids: sent, savedAt: knownEngineChats() };
      savedMove.current = done;
      setMove((now) => (now?.savedAt === null ? now : done));
    });
  }, [unsent, engineOn, known, stored, setSent, takeTheirs]);

  const changeOrder = React.useCallback(
    (ids: string[]) => {
      const number = ++lastMove.current;
      const wait = { ids, moved: movedIds(order, ids).filter(isKnownEngineChat) };
      waiting.current.set(number, wait);
      const keep = (sent: boolean) => {
        takeTheirs();
        const mine = wait.ids;
        waiting.current.delete(number);
        // An answer to an older move can come after a newer move that this browser holds.
        if (number < kept.current.number) return;
        setStored(mine);
        writeIdList(CHAT_ORDER_KEY, mine);
        held.current = readIdList(CHAT_ORDER_KEY);
        setSent(number, sent);
      };
      const engineIds = ids.filter(isKnownEngineChat);
      if (!engineOn || engineIds.length === 0) {
        // `adoptOrder` takes an order that the engine never had.
        keep(!unsent && (engineOn || !copied));
        return;
      }
      setMove({ number, ids, savedAt: null });
      // One after the other: the engine works out each move from the one before.
      saves.current = saves.current.then(async () => {
        let refused = false;
        takeTheirs();
        const sent = wait.ids.filter(isKnownEngineChat);
        try {
          // The engine puts only the moved chats in their new places, so the move of another window
          // stays. While the engine does not have the old order, or a move that waits in this browser,
          // the whole list goes: it holds them.
          await (isUnsent() || !isCopied()
            ? engineCall("organise", "setOrder", sent)
            : engineCall("organise", "setOrder", sent, wait.moved));
          noteCopied();
          setCopied(true);
          takeTheirs();
          savedMove.current = { number, ids: wait.ids, savedAt: knownEngineChats() };
          keep(true);
        } catch (error) {
          refused = !noAnswer(error);
          if (!refused) {
            savedMove.current = null;
            keep(false);
          }
        }
        waiting.current.delete(number);
        // The order of the next move holds this one too, so the engine gets its chats with that move.
        const [next] = waiting.current.values();
        if (refused && next) next.moved = [...new Set([...wait.moved, ...next.moved])];
        // The newest move shows the result.
        if (lastMove.current !== number) return;
        if (refused) toast.error(msg("organise_chats.change_failed"));
        setMove(savedMove.current);
      });
    },
    [engineOn, copied, unsent, order, setSent, takeTheirs],
  );
  return { order, changeOrder };
}
