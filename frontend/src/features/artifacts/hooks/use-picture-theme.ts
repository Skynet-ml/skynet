"use client";

import * as React from "react";

import { isEngineChat, keepEngineWatch, watchEngineChats } from "@/features/local-engine";

import { readAppToken } from "../lib/visual-browser";
import { pictureTheme } from "../lib/visual-page";

const noSubscription = () => () => {};

/**
 * While the user looks at a chat of the engine, the picture that its agent takes of a page has the colors of the app.
 * Without it, T3 takes the picture in its own dark theme.
 */
export function usePictureTheme(chatId: string | null): void {
  const inEngine = React.useSyncExternalStore(
    chatId ? watchEngineChats : noSubscription,
    () => isEngineChat(chatId),
    () => false,
  );
  React.useEffect(() => {
    if (!inEngine || !chatId) return;
    const root = document.documentElement;
    let sent = "";
    let stop = () => {};
    const send = () => {
      const theme = pictureTheme(root.classList.contains("dark"), readAppToken);
      const text = JSON.stringify(theme);
      if (text === sent) return;
      sent = text;
      stop();
      // Without it only the picture differs, so a failure shows nothing.
      stop = keepEngineWatch("visuals", "watchTheme", [chatId, theme], () => {}, () => {});
    };
    send();
    // The mode, the color theme and the user's own colors each change an attribute of the root.
    const observer = new MutationObserver(send);
    observer.observe(root, { attributes: true });
    return () => {
      observer.disconnect();
      stop();
    };
  }, [inEngine, chatId]);
}
