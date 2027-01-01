import { useCallback, useEffect, useSyncExternalStore } from "react";

import type { ChatFamily } from "../types";
import { isKnownEngineChat, onEngineChats } from "./chats";
import { engineCall } from "./client";
import { useEngineRead } from "./use-engine-read";

/**
 * The chats around one chat: its parent, its forks and side chats, and the agents that it started.
 * It reads again after each change of the chat list. `family` is null for a chat that the engine does
 * not hold, and until the first answer.
 */
export function useChatFamily(chatId: string | null | undefined): {
  family: ChatFamily | null;
  loading: boolean;
  failed: boolean;
  reload: () => Promise<void>;
} {
  const id = useSyncExternalStore(
    onEngineChats,
    () => (chatId && isKnownEngineChat(chatId) ? chatId : null),
    () => null,
  );
  const read = useCallback(
    async () => ({
      id,
      family: id === null ? null : await engineCall<ChatFamily>("threads", "family", id),
    }),
    [id],
  );
  const { shown, data, failed, reload } = useEngineRead(read);
  useEffect(() => (id === null ? undefined : onEngineChats(() => void reload())), [id, reload]);
  // The answer for the last chat stays until the next one arrives.
  const family = id !== null && data?.id === id ? data.family : null;
  return {
    family,
    loading: shown && id !== null && family === null && !failed,
    failed: id !== null && failed,
    reload,
  };
}
