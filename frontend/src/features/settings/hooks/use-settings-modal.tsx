"use client";

import * as React from "react";

import { desktopConnectorsBridge, startMcpDesktopFinish } from "@/shared/lib/mcp-desktop-finish";
import { parseOAuthFinish } from "@/shared/lib/oauth-finish";
import { takeOAuthReturn } from "@/shared/lib/oauth-return";

import { linkedSettingsTab } from "../lib/tabs";

interface SettingsActions {
  setOpen: (open: boolean) => void;
  /** Open the modal focused on a specific tab (e.g. the balance chip → wallet). */
  openTo: (tab: string, focus?: string) => void;
  /** Consume the pending target tab so it doesn't re-apply on the next manual open. */
  clearTarget: () => void;
  /** Consume the pending focus once the tab has acted on it. */
  clearFocus: () => void;
  /**
   * Open on a tab for the first-login setup, which frames one of its settings
   * from its own card: the modal then neither dims the page nor traps focus,
   * and only closing it from the setup dismisses it.
   */
  openGuided: (tab: string) => void;
}

interface SettingsModalContextValue extends SettingsActions {
  open: boolean;
  /** Tab to jump to on the next open, or null to keep the last/default tab. */
  targetTab: string | null;
  /** Item inside the target tab to bring forward (e.g. one connector), or null. */
  targetFocus: string | null;
  /** True while the setup holds the modal open. */
  guided: boolean;
}

const SettingsActionsContext = React.createContext<SettingsActions | null>(null);
const SettingsModalContext = React.createContext<SettingsModalContextValue | null>(null);

export function SettingsModalProvider({ children }: { children: React.ReactNode }) {
  const [open, setOpenState] = React.useState(false);
  const [targetTab, setTargetTab] = React.useState<string | null>(null);
  const [targetFocus, setTargetFocus] = React.useState<string | null>(null);
  const [guided, setGuided] = React.useState(false);

  React.useEffect(() => {
    const url = new URL(window.location.href);
    const linkedTab = url.searchParams.get("settings");
    if (!linkedTab) return;
    const requestedTab = linkedSettingsTab(linkedTab, url.searchParams);
    // A failed link stays here. A sign-in that a tab must still finish from the
    // URL fragment also stays, and that tab returns to the saved path after it.
    const pending = parseOAuthFinish(url.hash) !== null;
    const back = requestedTab === "connectors" && !pending ? takeOAuthReturn() : null;
    const failed = url.searchParams.has("connector_error");
    if (back && !failed) {
      window.location.replace(back);
      return;
    }
    setTargetTab(requestedTab);
    setOpenState(true);
    url.searchParams.delete("settings");
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  }, []);

  const openTo = React.useCallback((tab: string, focus?: string) => {
    setTargetTab(tab);
    setTargetFocus(focus ?? null);
    setGuided(false);
    setOpenState(true);
  }, []);

  // The Mac app finishes connector sign-ins here, so a sign-in also finishes
  // after the user closes Settings. A failure opens Connectors to show the error.
  React.useEffect(() => {
    const bridge = desktopConnectorsBridge();
    if (!bridge) return;
    return startMcpDesktopFinish(bridge, () => openTo("connectors"));
  }, [openTo]);

  const openGuided = React.useCallback((tab: string) => {
    setTargetTab(tab);
    setTargetFocus(null);
    setGuided(true);
    setOpenState(true);
  }, []);

  // Guided mode outlives the close so the modal leaves the way it came; any
  // other open is a normal one.
  const setOpen = React.useCallback((next: boolean) => {
    if (next) setGuided(false);
    setOpenState(next);
  }, []);

  const clearTarget = React.useCallback(() => setTargetTab(null), []);
  const clearFocus = React.useCallback(() => setTargetFocus(null), []);

  const actions = React.useMemo(
    () => ({ setOpen, openTo, clearTarget, clearFocus, openGuided }),
    [setOpen, openTo, clearTarget, clearFocus, openGuided],
  );
  const value = React.useMemo(
    () => ({ ...actions, open, targetTab, targetFocus, guided }),
    [actions, open, targetTab, targetFocus, guided],
  );
  return (
    <SettingsActionsContext.Provider value={actions}>
      <SettingsModalContext.Provider value={value}>{children}</SettingsModalContext.Provider>
    </SettingsActionsContext.Provider>
  );
}

export function useSettingsModal(): SettingsModalContextValue {
  const ctx = React.useContext(SettingsModalContext);
  if (!ctx) throw new Error("useSettingsModal must be used within SettingsModalProvider");
  return ctx;
}

/**
 * The actions alone, which never change. A component that only opens Settings
 * uses this, so it does not draw again each time Settings opens or closes.
 */
export function useSettingsActions(): SettingsActions {
  const ctx = React.useContext(SettingsActionsContext);
  if (!ctx) throw new Error("useSettingsActions must be used within SettingsModalProvider");
  return ctx;
}
