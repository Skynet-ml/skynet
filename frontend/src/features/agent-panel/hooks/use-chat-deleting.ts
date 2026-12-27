import * as React from "react";

import { isChatDeleting, onChatDeleting } from "../lib/conversation-api";

/** Whether a delete of the chat waits for the server's answer. */
export function useChatDeleting(conversationId: string): boolean {
  return React.useSyncExternalStore(
    onChatDeleting,
    () => isChatDeleting(conversationId),
    () => false,
  );
}
