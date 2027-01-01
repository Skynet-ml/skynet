"use client";

import * as React from "react";

import { popOutBridge, setAwayChat } from "@/features/pop-out/bridge";
import { useAwayChat, usePoppedOutChats } from "@/features/pop-out/hooks";
import { CHAT_PATH } from "./use-chat-deep-links";

const chatHref = (id: string) => `${CHAT_PATH}?chat=${encodeURIComponent(id)}`;

/**
 * Keep each chat in one window: a small window shows only its own chat, and the main window
 * lets go of a chat that has a small window.
 *
 * Args:
 *   shownChatId: The chat that this window shows.
 *   busyChatIds: The chats with a turn here; a change tries again to let go of a chat.
 *   showBlank: Put a blank chat in place of the shown one.
 *   leave: Let go of a chat and leave its turn running.
 *   pick: Open a chat in this window.
 *   push: Open a page in this window.
 *
 * Returns:
 *   `keepsChat` handles a pick of a chat that belongs to another window, and is false for the rest;
 *   `keepsNew` does the same for a new chat.
 */
export function usePopOut({
  shownChatId,
  busyChatIds,
  showBlank,
  leave,
  pick,
  push,
}: {
  shownChatId: string | null;
  busyChatIds: ReadonlySet<string>;
  showBlank: () => void;
  leave: (id: string) => void;
  pick: (id: string) => void;
  push: (href: string) => void;
}) {
  const popped = usePoppedOutChats();
  const away = useAwayChat();

  const sync = React.useEffectEvent(() => {
    const own = popOutBridge()?.chat ?? null;
    if (own !== null) {
      // A fork opens its new chat where it began; that chat belongs in the main window.
      if (shownChatId === null || shownChatId === own) return;
      void popOutBridge()?.go(chatHref(shownChatId)).catch(() => {});
      pick(own);
      return;
    }
    if (shownChatId !== null && popped.includes(shownChatId)) {
      setAwayChat(shownChatId);
      showBlank();
    }
    for (const id of popped) leave(id);
  });
  React.useEffect(() => sync(), [popped, shownChatId, busyChatIds]);

  // The small window closed, so its chat comes back to its place.
  const comeBack = React.useEffectEvent((id: string) => {
    setAwayChat(null);
    pick(id);
  });
  React.useEffect(() => {
    if (away !== null && !popped.includes(away)) comeBack(away);
  }, [away, popped]);

  const goTo = React.useEffectEvent((href: string) => push(href));
  React.useEffect(() => popOutBridge()?.onGo((href) => goTo(href)), []);

  const latest = React.useRef({ popped, showBlank });
  React.useLayoutEffect(() => {
    latest.current = { popped, showBlank };
  });
  const keepsChat = React.useCallback((id: string): boolean => {
    const own = popOutBridge()?.chat ?? null;
    if (own !== null) {
      if (id === own) return false;
      void popOutBridge()?.go(chatHref(id)).catch(() => {});
      return true;
    }
    if (!latest.current.popped.includes(id)) {
      setAwayChat(null);
      return false;
    }
    setAwayChat(id);
    latest.current.showBlank();
    return true;
  }, []);

  const keepsNew = React.useCallback((href: string): boolean => {
    const bridge = popOutBridge();
    if (!bridge || bridge.chat === null) {
      setAwayChat(null);
      return false;
    }
    void bridge.go(href).catch(() => {});
    return true;
  }, []);

  return { keepsChat, keepsNew };
}
