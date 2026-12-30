"use client";

import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { NEXT_CHAT_EVENT, requestSidebarToggle } from "@/shared/lib/sidebar-toggle";
import { chatShortcut, steppedChat } from "../lib/chat-shortcuts";

type ShortcutActions = {
  /** The chats in the order that the list shows. */
  ids: readonly string[];
  activeId: string | null;
  onNew: () => void;
  onPick: (id: string) => void;
  onTogglePin: (id: string) => void;
  onMarkUnread: (id: string) => void;
};

/** An open dialog covers the chats, so their keys wait until it closes. */
const OPEN_DIALOG =
  '[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]';

/**
 * The keys of the chat list, from any place in the app. The terminal keeps its keys, and a key
 * that the focused control used does nothing here.
 */
export function useChatShortcuts(enabled: boolean, actions: ShortcutActions): void {
  const onNextChat = React.useEffectEvent(() => {
    const id = steppedChat(actions.ids, actions.activeId, 1);
    if (id && id !== actions.activeId) actions.onPick(id);
  });
  const onKeyDown = React.useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.repeat || event.isComposing) return;
    if (event.target instanceof Element && event.target.closest(".xterm")) return;
    const shortcut = chatShortcut(event, Boolean(window.skynetDesktop));
    if (!shortcut || document.querySelector(OPEN_DIALOG)) return;
    event.preventDefault();
    const { ids, activeId } = actions;
    switch (shortcut.type) {
      case "new":
        return actions.onNew();
      case "toggle-sidebar":
        return requestSidebarToggle();
      case "pin":
        return activeId ? actions.onTogglePin(activeId) : undefined;
      case "unread":
        return activeId ? actions.onMarkUnread(activeId) : undefined;
      default: {
        const id =
          shortcut.type === "jump" ? ids[shortcut.index] : steppedChat(ids, activeId, shortcut.by);
        if (id && id !== activeId) actions.onPick(id);
      }
    }
  });
  React.useEffect(() => {
    if (!enabled) return;
    const listener = (event: KeyboardEvent) => onKeyDown(event);
    const next = () => onNextChat();
    window.addEventListener("keydown", listener);
    window.addEventListener(NEXT_CHAT_EVENT, next);
    return () => {
      window.removeEventListener("keydown", listener);
      window.removeEventListener(NEXT_CHAT_EVENT, next);
    };
  }, [enabled]);
}

/**
 * Put the open chat's status before the window title, for a screen reader and the window switcher.
 * The chat's name stays out of it, because a shared screen shows the title. In the Mac app the user
 * chooses both together in Settings, and broadcast mode takes them out again.
 */
export function useStatusTitle(status: string | null, chatName?: string | null): void {
  const { statusInWindowTitle } = useDevicePrefs();
  const broadcasting = useBroadcastOn();
  const local = isLocalMode();
  const shown = local
    ? statusInWindowTitle && !broadcasting
      ? [status, chatName].filter(Boolean).join(" · ")
      : ""
    : status;
  React.useEffect(() => {
    if (!shown) return;
    const base = document.title;
    const title = `${shown} · ${base}`;
    document.title = title;
    return () => {
      // A page that opened in the meantime has its own title.
      if (document.title === title) document.title = base;
    };
  }, [shown]);
}
