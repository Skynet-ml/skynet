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

/** Only the Mac app's main window opens such a window, and only for a chat of the engine. */
function canPopOut(chat: string): boolean {
  const bridge = popOutBridge();
  if (!bridge || bridge.chat !== null || webPicked()) return false;
  return engineHasChats() && isKnownEngineChat(chat);
}

/** Open the chat's own window for its key. False when this chat cannot have one. */
export function popOutChat(chat: string): boolean {
  if (!canPopOut(chat)) return false;
  void openPopOut(chat);
  return true;
}

/** `PopOutItem` for one chat that can have its own window. */
export function ChatPopOutItem({ chat }: { chat: string }) {
  if (!canPopOut(chat)) return null;
  return <PopOutItem onPopOut={() => void openPopOut(chat)} />;
}
