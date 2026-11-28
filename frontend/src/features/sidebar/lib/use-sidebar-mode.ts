"use client";

import * as React from "react";

/** What the sidebar lists: agent chats or optimization runs. */
export type SidebarMode = "chats" | "optimizations";

export const SIDEBAR_MODE_STORAGE_KEY = "app.sidebar.mode";

/**
 * Hold the sidebar's mode. Chats is the default; the last choice persists.
 * While the setup tour runs, and when the agent is off, the mode is Optimizations.
 *
 * Args:
 *   chatsEnabled: Whether the agent, and so the Chats view, is on.
 *
 * Returns:
 *   The mode and its setter.
 */
export function useSidebarMode(
  chatsEnabled: boolean,
): [SidebarMode, (next: SidebarMode) => void] {
  const [mode, setMode] = React.useState<SidebarMode>("chats");
  React.useEffect(() => {
    try {
      if (window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY) === "optimizations") {
        setMode("optimizations");
      }
    } catch {
      /* storage disabled: keep the default */
    }
  }, []);
  // The setup tour points at the run list, so the list shows while the tour
  // runs. The saved choice stays as it is.
  const [touring, setTouring] = React.useState(false);
  React.useEffect(() => {
    const root = document.documentElement;
    const read = () => setTouring(root.hasAttribute("data-setup-tour"));
    read();
    const observer = new MutationObserver(read);
    observer.observe(root, { attributes: true, attributeFilter: ["data-setup-tour"] });
    return () => observer.disconnect();
  }, []);
  const change = React.useCallback((next: SidebarMode) => {
    setMode(next);
    try {
      window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, next);
    } catch {
      /* storage disabled: the choice lasts for this page only */
    }
  }, []);
  return [touring || !chatsEnabled ? "optimizations" : mode, change];
}
