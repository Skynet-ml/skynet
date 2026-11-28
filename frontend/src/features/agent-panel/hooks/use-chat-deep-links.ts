"use client";

import * as React from "react";

/** The page that owns the chat links. */
export const CHAT_PATH = "/chat";

export interface ChatDeepLinkArgs {
  pathname: string | null;
  searchParams: Pick<URLSearchParams, "get">;
  /** The setup's chat holds only the setup chat, so links wait until it closes. */
  inSetup: boolean;
  onOpen: (id: string) => void;
  onNew: () => void;
  /** Strip the link from the URL. */
  replace: (href: string) => void;
}

/**
 * Handle the /chat page's links: ``?chat=<id>`` opens one chat and ``?new=1``
 * opens a blank one.
 *
 * The panel mounts in the app shell, but the links count only on /chat:
 * other pages use the same params for their own links (``/tagger?new=1``).
 * Each param goes from the URL at once, so a refresh or back-nav does not
 * act on it again. The chat mark clears once the param is gone, so the same
 * chat can open again.
 */
export function useChatDeepLinks({
  pathname,
  searchParams,
  inSetup,
  onOpen,
  onNew,
  replace,
}: ChatDeepLinkArgs): void {
  const onChat = pathname === CHAT_PATH;
  const chatId = onChat ? searchParams.get("chat") : null;
  const wantsNew = onChat && searchParams.get("new") === "1";

  const openedRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!chatId) {
      openedRef.current = null;
      return;
    }
    if (inSetup || openedRef.current === chatId) return;
    openedRef.current = chatId;
    onOpen(chatId);
    replace(CHAT_PATH);
  }, [chatId, inSetup, onOpen, replace]);

  React.useEffect(() => {
    if (inSetup || !wantsNew) return;
    onNew();
    replace(CHAT_PATH);
  }, [inSetup, wantsNew, onNew, replace]);
}
