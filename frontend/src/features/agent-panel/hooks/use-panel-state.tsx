"use client";

import * as React from "react";

interface PanelState {
  /** Element the chat renders into while a surface (the /chat page, the wizard) hosts it. */
  panelDock: HTMLElement | null;
  /** Dock the chat into ``el``; returns the undo for the caller's unmount. */
  registerPanelDock: (el: HTMLElement) => () => void;
  /** The chat on view in the panel, for the sidebar's highlight. */
  activeChatId: string | null;
  /** Chats with a turn still running, for the sidebar's busy dots. */
  busyChatIds: ReadonlySet<string>;
  /** Chats that wait for the user's answer or approval, for the sidebar's question marks. */
  waitingChatIds: ReadonlySet<string>;
  /** The panel reports its chats here. */
  reportChats: (
    activeId: string | null,
    busyIds: ReadonlySet<string>,
    waitingIds: ReadonlySet<string>,
  ) => void;
}

const NO_CHATS: ReadonlySet<string> = new Set();

function sameIds(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  if (a.size !== b.size) return false;
  for (const id of a) if (!b.has(id)) return false;
  return true;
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

  const [chats, setChats] = React.useState({
    activeId: null as string | null,
    busyIds: NO_CHATS,
    waitingIds: NO_CHATS,
  });
  // The busy set is a new object on each streamed chunk; keep the old one
  // while its ids stay the same, so the shell does not render again.
  const reportChats = React.useCallback(
    (activeId: string | null, busyIds: ReadonlySet<string>, waitingIds: ReadonlySet<string>) => {
      setChats((prev) =>
        prev.activeId === activeId &&
        sameIds(prev.busyIds, busyIds) &&
        sameIds(prev.waitingIds, waitingIds)
          ? prev
          : { activeId, busyIds, waitingIds },
      );
    },
    [],
  );

  const value = React.useMemo<PanelState>(
    () => ({
      panelDock,
      registerPanelDock,
      activeChatId: chats.activeId,
      busyChatIds: chats.busyIds,
      waitingChatIds: chats.waitingIds,
      reportChats,
    }),
    [panelDock, registerPanelDock, chats, reportChats],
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
