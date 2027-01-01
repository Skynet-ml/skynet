"use client";

import * as React from "react";

import { useEngineOn } from "@/features/devices";
import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle } from "@/shared/ui/icons";

import type { TabView } from "./registry";

// The tab and the chat panel are apart in the tree, and the panel holds what the side chats need. The
// panel draws them in an element of its own, and the tab shows that element. A hidden tab stops its
// effects, so an element that belongs to the tab would lose the unsent text at each tab switch.
let node: HTMLElement | null = null;
let shown = false;
const listeners = new Set<() => void>();
const subscribe = (cb: () => void) => {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
};
const tell = () => {
  for (const cb of [...listeners]) cb();
};

/** Give the tab the element with the side chats of the open chat. Call the result to take it back. */
export function publishSideChats(element: HTMLElement): () => void {
  node = element;
  tell();
  return () => {
    if (node !== element) return;
    node = null;
    tell();
  };
}

/** Whether the tab is on screen, so the panel must draw the side chats. */
export function useSideChatsShown(): boolean {
  return React.useSyncExternalStore(
    subscribe,
    () => shown,
    () => false,
  );
}

/** Whether a chat can have side chats: the engine holds it, and it is not a side chat itself. */
export function useTakesSideChats(chatId: string | null | undefined): boolean {
  return React.useSyncExternalStore(
    onEngineChats,
    () => !!chatId && knownEngineChat(chatId)?.sideChat === false,
    () => false,
  );
}

function SideChatsBody() {
  const engineOn = useEngineOn();
  const box = React.useRef<HTMLDivElement>(null);
  const element = React.useSyncExternalStore(
    subscribe,
    () => node,
    () => null,
  );
  React.useEffect(() => {
    if (!engineOn) return;
    shown = true;
    tell();
    return () => {
      shown = false;
      tell();
    };
  }, [engineOn]);
  React.useLayoutEffect(() => {
    if (!engineOn || !element) return;
    box.current?.append(element);
    return () => element.remove();
  }, [engineOn, element]);
  // A tab of an earlier session can come back while the engine is off.
  if (!engineOn) return null;
  return <div ref={box} data-side-chats-tab="" className="flex min-h-0 flex-1 flex-col" />;
}

/** The Side chats tab: the open chat's side chats, or one of them. */
export const sideChatsTab: TabView = {
  name: () => msg("side_chats.title"),
  Label: () => (
    <>
      <ChatsCircle className="size-3.5 shrink-0" aria-hidden />
      {msg("side_chats.title")}
    </>
  ),
  Body: SideChatsBody,
};
