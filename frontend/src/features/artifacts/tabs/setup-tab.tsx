"use client";

import * as React from "react";

// A deep import: the submit feature index imports the artifacts feature back.
import { ChatSetup } from "@/features/submit/components/v2/UnifiedWizard";
import { msg } from "@/shared/lib/messages";
import { SlidersHorizontal } from "@/shared/ui/icons";

import type { TabView } from "./registry";

/**
 * The Setup tab, one per chat (id `setup`): the wizard of the chat's draft.
 * Only the selected tab's body mounts, so the pane holds the agent's queued
 * launch in `ctx.setupLaunch`. The body starts the run when the count is above
 * 0, on mount or on a change, and then calls `ctx.takeSetupLaunch`.
 */
export const setupTab: TabView = {
  name: () => msg("artifacts.setup_tab"),
  Label: () => (
    <>
      <SlidersHorizontal className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">{msg("artifacts.setup_tab")}</span>
    </>
  ),
  Body: ({ ctx }) => <ChatSetup launches={ctx.setupLaunch} onLaunched={ctx.takeSetupLaunch} />,
};
