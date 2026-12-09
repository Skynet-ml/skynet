"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { FolderOpen } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

/** The Files tab: the file explorer and the draft's diff, which the host passes in. The pane keeps it mounted. */
export const changesTab: TabView = {
  name: () => msg("artifacts.files_tab"),
  Label: () => (
    <>
      <FolderOpen className="size-3.5" aria-hidden />
      {msg("artifacts.files_tab")}
    </>
  ),
  Body: ({ ctx }: TabProps) => <>{ctx.changes}</>,
};
