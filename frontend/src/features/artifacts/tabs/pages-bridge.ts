import { engineInLinuxNow } from "@/features/computer-links/wsl-bridge";
import { isKnownEngineChat } from "@/features/local-engine/chats";

import { browserBridge, type BrowserBridge } from "./browser-state";

/**
 * Return the bridge for the pages of a chat.
 *
 * Args:
 *   chatId: The chat; null for one without its first turn.
 *
 * Returns:
 *   The bridge, or null while the engine's own browser holds the pages. The engine cannot reach the
 *   browser of the desktop app from a Linux system of WSL. A chat of another agent still uses it there.
 */
export function pagesBridge(chatId: string | null | undefined): BrowserBridge | null {
  return engineInLinuxNow() && (!chatId || isKnownEngineChat(chatId)) ? null : browserBridge();
}
