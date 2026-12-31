import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { isKnownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { LinkAccess } from "@/features/local-engine/types";
import { isLocalMode } from "@/shared/lib/runtime-env";

/** The most that a chat from another computer may do here, or null. `end` takes the limit away. */
export function useChatLimit(chatId: string | null): { limit: LinkAccess | null; end: () => Promise<void> } {
  const known = React.useSyncExternalStore(
    onEngineChats,
    () => isLocalMode() && isKnownEngineChat(chatId),
    () => false,
  );
  const [read, setRead] = React.useState<{ chatId: string; limit: LinkAccess | null } | null>(null);
  React.useEffect(() => {
    if (!known || !chatId) return;
    let current = true;
    engineCall<LinkAccess | null>("handoff", "limit", chatId).then(
      (limit) => current && setRead({ chatId, limit }),
      // The engine keeps the limit also when this row does not show.
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [known, chatId]);
  return {
    limit: read?.chatId === chatId ? read.limit : null,
    end: async () => {
      if (!chatId) return;
      await engineCall<void>("handoff", "adopt", chatId);
      setRead({ chatId, limit: null });
    },
  };
}
