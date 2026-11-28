"use client";

import * as React from "react";

/** What the sidebar lists: agent chats or optimization runs. */
export type SidebarMode = "chats" | "optimizations";

export const SIDEBAR_MODE_STORAGE_KEY = "app.sidebar.mode";

const modeListeners = new Set<() => void>();
// The choice for this page when storage is disabled.
let pageMode: SidebarMode = "chats";

function subscribeMode(listener: () => void): () => void {
  modeListeners.add(listener);
  return () => modeListeners.delete(listener);
}

function savedMode(): SidebarMode {
  try {
    return window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY) === "optimizations"
      ? "optimizations"
      : "chats";
  } catch {
    return pageMode;
  }
}

// The server cannot read storage: the mode is unknown until the client reads it,
// so neither view loads its list for a mode that may not show.
function unknownMode(): null {
  return null;
}

function subscribeTour(listener: () => void): () => void {
  const observer = new MutationObserver(listener);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-setup-tour"],
  });
  return () => observer.disconnect();
}

function touring(): boolean {
  return document.documentElement.hasAttribute("data-setup-tour");
}

function notTouring(): boolean {
  return false;
}

/**
 * Hold the sidebar's mode. Chats is the default; the last choice persists.
 * While the setup tour runs, and when the agent is off, the mode is Optimizations.
 *
 * The first client render already reads the saved choice, so a saved
 * Optimizations never shows Chats (and loads its list) for a frame.
 *
 * Args:
 *   chatsEnabled: Whether the agent, and so the Chats view, is on.
 *
 * Returns:
 *   The mode (null while the server renders, as storage is unknown there) and its setter.
 */
export function useSidebarMode(
  chatsEnabled: boolean,
): [SidebarMode | null, (next: SidebarMode) => void] {
  const mode = React.useSyncExternalStore(subscribeMode, savedMode, unknownMode);
  // The setup tour points at the run list, so the list shows while the tour
  // runs. The saved choice stays as it is.
  const inTour = React.useSyncExternalStore(subscribeTour, touring, notTouring);
  const change = React.useCallback((next: SidebarMode) => {
    pageMode = next;
    try {
      window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, next);
    } catch {
      /* storage disabled: the choice lasts for this page only */
    }
    for (const listener of modeListeners) listener();
  }, []);
  if (inTour || !chatsEnabled) return ["optimizations", change];
  return [mode, change];
}
