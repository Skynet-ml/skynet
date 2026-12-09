"use client";

import { useMemo } from "react";
import {
  addChatShareMember,
  getChatSharing,
  putChatSharing,
  removeChatShareMember,
  transferChatOwnership,
  updateChatShareMember,
  type ChatSharingState,
} from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { ObjectShareDialog, type ShareTarget } from "@/shared/ui/share-dialog";

/**
 * The share dialog of an agent chat. The copy link points at ``/chat/share/{token}``,
 * a read-only view with a Fork button. The Mac app shows the hosted-account notice,
 * because a chat on this computer cannot open for another person.
 */
export function ChatShareDialog({
  conversationId,
  open,
  onOpenChange,
}: {
  conversationId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const target = useMemo<ShareTarget<ChatSharingState>>(() => {
    const id = parseSourceKey(conversationId).id;
    return {
      kind: "chat",
      load: () => getChatSharing(id),
      put: (body) => putChatSharing(id, body),
      addMember: (body) => addChatShareMember(id, body),
      updateMember: (username, body) => updateChatShareMember(id, username, body),
      removeMember: (username) => removeChatShareMember(id, username),
      transfer: (username) => transferChatOwnership(id, username),
      linkPath: (token) => `/chat/share/${token}`,
      // An editor continues the owner's real chat, so only a named invite grants it.
      linkRoles: ["viewer"],
    };
  }, [conversationId]);
  return <ObjectShareDialog target={target} open={open} onOpenChange={onOpenChange} hideTrigger />;
}
