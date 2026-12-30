"use client";

import { toast } from "react-toastify";

import { engineHasChats, isKnownEngineChat } from "@/features/local-engine/chats";
import { webPicked } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { popOutBridge } from "../bridge";
import { PopOutItem } from "./PopOut";

/** Open the chat's own window, or bring it to the front; say so when no window opens. */
export async function openPopOut(chat: string): Promise<void> {
  const opened = await popOutBridge()
    ?.open(chat)
    .catch(() => false);
  if (!opened) toast.error(msg("pop_out.failed"));
}

/** `PopOutItem` for one chat. Only the Mac app's main window has it, and only for a chat of the engine. */
export function ChatPopOutItem({ chat }: { chat: string }) {
  const bridge = popOutBridge();
  if (!bridge || bridge.chat !== null || webPicked()) return null;
  if (!engineHasChats() || !isKnownEngineChat(chat)) return null;
  return <PopOutItem onPopOut={() => void openPopOut(chat)} />;
}
