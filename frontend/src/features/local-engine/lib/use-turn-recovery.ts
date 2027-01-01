import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";

import type { TurnRecovery } from "../types";
import { knownEngineChat, onEngineChats } from "./chats";
import { engineCall } from "./client";
import { useEngineRead } from "./use-engine-read";

/**
 * What the user can do with a chat whose turn did not end well, and whether its CLI session is open.
 * It reads again when the chat starts or stops to work. `recovery` is null for a chat that the
 * engine does not hold, and until the first answer.
 */
export function useTurnRecovery(chatId: string | null | undefined): {
  recovery: TurnRecovery | null;
  reload: () => Promise<void>;
} {
  // A working chat changes all the time, and its answer does not change before it stops.
  const state = useSyncExternalStore(
    onEngineChats,
    () => {
      const chat = chatId ? knownEngineChat(chatId) : undefined;
      if (!chat) return null;
      return ["starting", "running", "waiting"].includes(chat.status) ? "working" : `${chat.status} ${chat.updatedAt}`;
    },
    () => null,
  );
  const id = state === null ? null : (chatId ?? null);
  const read = useCallback(
    async () => ({
      id,
      recovery: id === null ? null : await engineCall<TurnRecovery>("turns", "recovery", id),
    }),
    [id],
  );
  const { data, reload } = useEngineRead(read);
  const last = useRef({ id, state });
  useEffect(() => {
    const before = last.current;
    last.current = { id, state };
    // A new chat is a new read already.
    if (before.id === id && before.state !== state) void reload();
  }, [id, state, reload]);
  return { recovery: id !== null && data?.id === id ? data.recovery : null, reload };
}
