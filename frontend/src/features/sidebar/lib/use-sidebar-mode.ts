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

// The tour's attribute value names the list its stop shows; empty means the run list.
function touring(): string | null {
  return document.documentElement.getAttribute("data-setup-tour");
}

function notTouring(): null {
  return null;
}

/**
 * Hold the sidebar's mode. Chats is the default; the last choice persists.
 * When the agent is off, the mode is Optimizations. While the setup tour runs,
 * the mode is the list its stop shows.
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
  // The setup tour shows the list its stop points at: the chats on the chats
  // stop, the run list on every other stop. The saved choice stays as it is.
  const tour = React.useSyncExternalStore(subscribeTour, touring, notTouring);
  const change = React.useCallback((next: SidebarMode) => {
    pageMode = next;
    try {
      window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, next);
    } catch {
      /* storage disabled: the choice lasts for this page only */
    }
    for (const listener of modeListeners) listener();
  }, []);
  if (!chatsEnabled) return ["optimizations", change];
  if (tour !== null) return [tour === "chats" ? "chats" : "optimizations", change];
  return [mode, change];
}
