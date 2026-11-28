"use client";

import * as React from "react";

interface PanelState {
  /** Element the chat renders into while a surface (the /chat page, the wizard) hosts it. */
  panelDock: HTMLElement | null;
  /** Dock the chat into ``el``; returns the undo for the caller's unmount. */
  registerPanelDock: (el: HTMLElement) => () => void;
}

const PanelContext = React.createContext<PanelState | null>(null);

/**
 * Provides where the generalist chat shows: the dock a surface registered.
 *
 * Mounted once in the app shell so the chat's thread survives route changes.
 * The chat shows only while a dock is registered: the /chat page or the
 * wizard's Auto pane. To open a chat elsewhere, go to ``/chat`` (with
 * ``?chat=<id>`` for one conversation).
 */
export function GeneralistPanelProvider({ children }: { children: React.ReactNode }) {
  // Last registration wins; the undo only clears its own element, so an
  // unmount racing a sibling's mount stays consistent.
  const [panelDock, setPanelDock] = React.useState<HTMLElement | null>(null);
  const registerPanelDock = React.useCallback((el: HTMLElement) => {
    setPanelDock(el);
    return () => setPanelDock((prev) => (prev === el ? null : prev));
  }, []);

  const value = React.useMemo<PanelState>(
    () => ({ panelDock, registerPanelDock }),
    [panelDock, registerPanelDock],
  );

  return <PanelContext.Provider value={value}>{children}</PanelContext.Provider>;
}

export function useGeneralistPanelState(): PanelState {
  const ctx = React.useContext(PanelContext);
  if (!ctx) {
    throw new Error("useGeneralistPanelState must be used within GeneralistPanelProvider");
  }
  return ctx;
}

/**
 * Like {@link useGeneralistPanelState}, but null when the agent feature is
 * disabled (the provider isn't mounted then). For chrome that merely adapts
 * to the agent — e.g. the chat dock — rather than requiring it.
 */
export function useGeneralistPanelStateOptional(): PanelState | null {
  return React.useContext(PanelContext);
}
