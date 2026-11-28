"use client";

import { AgentPanelDock } from "./AgentPanelDock";

/**
 * Show the agent chat full screen, below the header, as the setup does.
 *
 * This is the only place the chat shows outside the setup: the chat portals
 * into the dock. The phone shell's tab bar also takes its height.
 *
 * Returns:
 *   The full-height chat host.
 */
export function AgentChatPage() {
  return (
    <div className="relative h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px))]">
      <AgentPanelDock className="absolute inset-0" />
    </div>
  );
}
