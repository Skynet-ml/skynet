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
import { withEngineOrder } from "../lib/chat-order";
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
  React.useEffect(() => {
    const ids = readIdList(CHAT_ORDER_KEY);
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
    engineCall("organise", "adoptOrder", ids)
      .then(() => {
        noteCopied();
        setCopied(true);
      })
      // The next list of the engine tries again. Until then the browser's order shows.
      .catch(() => {})
      .finally(() => {
        copying.current = false;
      });
  }, [copied, unsent, engineOn, known, stored]);

  const [move, setMove] = React.useState<Move | null>(null);
  const lastMove = React.useRef(0);
  /** The last move that the engine saved. It shows again when a later one fails. */
  const savedMove = React.useRef<Move | null>(null);
  const saves = React.useRef<Promise<void>>(Promise.resolve());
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
      try {
        await engineCall("organise", "setOrder", engineIds);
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
      const done: Move = { number, ids: stored, savedAt: knownEngineChats() };
      savedMove.current = done;
      setMove((now) => (now?.savedAt === null ? now : done));
    });
  }, [unsent, engineOn, known, stored, setSent]);

  const changeOrder = React.useCallback(
    (ids: string[]) => {
      const number = ++lastMove.current;
      const keep = (sent: boolean) => {
        // An answer to an older move can come after a newer move that this browser holds.
        if (number < kept.current.number) return;
        setStored(ids);
        writeIdList(CHAT_ORDER_KEY, ids);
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
        try {
          await engineCall("organise", "setOrder", engineIds);
          noteCopied();
          setCopied(true);
          savedMove.current = { number, ids, savedAt: knownEngineChats() };
          keep(true);
        } catch (error) {
          refused = !noAnswer(error);
          if (!refused) {
            savedMove.current = null;
            keep(false);
          }
        }
        // A newer move holds this one too, and gets its own answer.
        if (lastMove.current !== number) return;
        if (refused) toast.error(msg("organise_chats.change_failed"));
        setMove(savedMove.current);
      });
    },
    [engineOn, copied, unsent, setSent],
  );
  return { order, changeOrder };
}
