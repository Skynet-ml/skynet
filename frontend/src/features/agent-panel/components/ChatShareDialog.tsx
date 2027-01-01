"use client";

import { useMemo } from "react";
import { isKnownEngineChat } from "@/features/local-engine/chats";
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

import { GuestLinkPanel } from "./GuestLinkPanel";

/**
 * The share dialog of an agent chat. The copy link points at ``/chat/share/{token}``,
 * a read-only view with a Fork button. In the Mac app a Web chat (of the linked
 * hosted account) shares through the hosted proxy. A chat of the local engine
 * offers a live link for one guest; another chat on this computer shows the local
 * notice, because it cannot open for another person.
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
    const { id, source } = parseSourceKey(conversationId);
    return {
      kind: "chat",
      source,
      load: () => getChatSharing(id, source),
      put: (body) => putChatSharing(id, body, source),
      addMember: (body) => addChatShareMember(id, body, source),
      updateMember: (username, body) => updateChatShareMember(id, username, body, source),
      removeMember: (username) => removeChatShareMember(id, username, source),
      transfer: (username) => transferChatOwnership(id, username, source),
      linkPath: (token) => `/chat/share/${token}`,
      // An editor continues the owner's real chat, so only a named invite grants it.
      linkRoles: ["viewer"],
    };
  }, [conversationId]);
  return (
    <ObjectShareDialog
      // The dialog keeps the state it loaded, so another chat needs a new one.
      key={conversationId}
      target={target}
      open={open}
      onOpenChange={onOpenChange}
      hideTrigger
      localBody={isKnownEngineChat(conversationId) ? <GuestLinkPanel chatId={conversationId} /> : undefined}
    />
  );
}
