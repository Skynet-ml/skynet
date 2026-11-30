import * as React from "react";

import type { SidebarMode } from "../lib/use-sidebar-mode";

/**
 * Switch the sidebar to Chats when the rail expands on /chat.
 *
 * The collapsed rail hides the chat list, so on /chat an expand opens the
 * Chats view. An expand on any other page keeps the saved mode.
 *
 * Args:
 *   isCollapsed: Whether the rail shows collapsed now.
 *   pathname: The current route.
 *   chatsEnabled: Whether the Chats view is on.
 *   setMode: The sidebar mode setter.
 */
export function useChatsOnExpand(
  isCollapsed: boolean,
  pathname: string,
  chatsEnabled: boolean,
  setMode: (next: SidebarMode) => void,
): void {
  const wasCollapsed = React.useRef(isCollapsed);
  React.useEffect(() => {
    if (wasCollapsed.current && !isCollapsed && pathname === "/chat" && chatsEnabled) {
      setMode("chats");
    }
    wasCollapsed.current = isCollapsed;
  }, [isCollapsed, pathname, chatsEnabled, setMode]);
}
