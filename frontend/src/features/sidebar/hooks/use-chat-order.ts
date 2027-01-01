import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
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
const NO_CHATS: readonly ChatSummary[] = [];

/** A move that the engine's list does not show yet. */
interface Move {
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
  React.useEffect(() => {
    const ids = readIdList(CHAT_ORDER_KEY);
    setStored(ids);
    setCopied(ids.length === 0 || isCopied());
  }, []);

  const copying = React.useRef(false);
  React.useEffect(() => {
    if (copied || copying.current || !engineOn) return;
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
  }, [copied, engineOn, known, stored]);

  const [move, setMove] = React.useState<Move | null>(null);
  const lastMove = React.useRef<Move | null>(null);
  const saves = React.useRef<Promise<void>>(Promise.resolve());
  const order = React.useMemo(() => {
    if (move && (move.savedAt === null || move.savedAt === known)) return move.ids;
    return engineOn && copied ? withEngineOrder(stored, known) : stored;
  }, [move, known, engineOn, copied, stored]);

  const changeOrder = React.useCallback(
    (ids: string[]) => {
      const keep = (list: string[]) => {
        setStored(list);
        writeIdList(CHAT_ORDER_KEY, list);
      };
      const engineIds = ids.filter(isKnownEngineChat);
      if (!engineOn || engineIds.length === 0) {
        keep(ids);
        return;
      }
      const mine: Move = { ids, savedAt: null };
      lastMove.current = mine;
      setMove(mine);
      // One after the other: the engine works out each move from the one before.
      saves.current = saves.current.then(async () => {
        let saved = true;
        try {
          await engineCall("organise", "setOrder", engineIds);
          noteCopied();
          setCopied(true);
        } catch {
          saved = false;
        }
        // A newer move holds this one too, and gets its own answer.
        if (lastMove.current !== mine) return;
        if (saved) keep(ids);
        else toast.error(msg("organise_chats.change_failed"));
        setMove(saved ? { ids, savedAt: knownEngineChats() } : null);
      });
    },
    [engineOn],
  );
  return { order, changeOrder };
}
