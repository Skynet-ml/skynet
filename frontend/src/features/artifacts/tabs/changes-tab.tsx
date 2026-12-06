"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { GitDiff } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

/** The Changes tab: the draft's diff, which the host passes in. The pane keeps it mounted. */
export const changesTab: TabView = {
  name: () => msg("submit.agentic_ide.changes_tab"),
  Label: () => (
    <>
      <GitDiff className="size-3.5" aria-hidden />
      {msg("submit.agentic_ide.changes_tab")}
    </>
  ),
  Body: ({ ctx }: TabProps) => <>{ctx.changes}</>,
};
