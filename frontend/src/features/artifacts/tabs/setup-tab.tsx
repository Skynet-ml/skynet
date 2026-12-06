"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { SlidersHorizontal } from "@/shared/ui/icons";

import type { TabView } from "./registry";

/**
 * The Setup tab, one per chat (id `setup`). A stub for now: the run's setup moves
 * here in a later issue (SKY-1152). Only the selected tab's body mounts, so the
 * pane holds the agent's queued launch in `ctx.setupLaunch`. That body starts the
 * run when the count is above 0, on mount or on a change, and then calls
 * `ctx.takeSetupLaunch`.
 */
export const setupTab: TabView = {
  name: () => msg("artifacts.setup_tab"),
  Label: () => (
    <>
      <SlidersHorizontal className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">{msg("artifacts.setup_tab")}</span>
    </>
  ),
  Body: () => (
    <div className="flex min-h-0 flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
      {msg("artifacts.setup_tab.placeholder")}
    </div>
  ),
};
