"use client";

import type * as React from "react";

import { AwayChat } from "@/features/pop-out";

import { AgentPanelDock } from "./AgentPanelDock";

/**
 * Show the agent chat full screen, below the header, as the setup does.
 *
 * This is the only place the chat shows outside the setup: the chat portals
 * into the dock. The phone shell's tab bar also takes its height.
 *
 * Args:
 *   layout: Places the docked chat in the page, for example beside the pane.
 *
 * Returns:
 *   The full-height chat host.
 */
export function AgentChatPage({
  layout = (chat) => chat,
}: {
  layout?: (chat: React.ReactNode) => React.ReactNode;
}) {
  return (
    <div className="relative h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px))]">
      {layout(
        <AwayChat>
          <AgentPanelDock className="absolute inset-0" />
        </AwayChat>,
      )}
    </div>
  );
}
