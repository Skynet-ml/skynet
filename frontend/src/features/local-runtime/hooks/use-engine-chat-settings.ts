"use client";

import * as React from "react";
import { engineCall, isEngineChat, watchEngineChats } from "@/features/local-engine";
import type { PermissionMode } from "@/features/local-engine/types";

const noSubscription = () => () => {};

/** Gives the engine the user's present chat settings: the permission mode of new chats, the offer to compact an idle chat, and compaction beside the turn. */
export function useEngineChatSettings(chatId: string | null, permissionMode?: PermissionMode, compactIdle?: boolean, backgroundCompaction?: boolean): void {
  const engineChat = React.useSyncExternalStore(
    chatId ? watchEngineChats : noSubscription,
    () => isEngineChat(chatId),
    () => false,
  );
  React.useEffect(() => {
    if (!engineChat) return;
    // Each message has its own mode, and Skynet shows the offer itself. So a failed change stops nothing.
    engineCall("chatSettings", "change", { permissionMode, idleCompaction: compactIdle === undefined ? undefined : compactIdle ? "onReturn" : "off", backgroundCompaction }).catch(() => {});
  }, [engineChat, permissionMode, compactIdle, backgroundCompaction]);
}
