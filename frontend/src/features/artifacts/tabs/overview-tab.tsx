"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { GridFour } from "@/shared/ui/icons";

import type { TabView } from "./registry";

/** The Overview tab: the menu of the kinds to open. The pane draws the menu, as a pick replaces the tab. */
export const overviewTab: TabView = {
  name: () => msg("artifacts.overview.tab"),
  Label: () => (
    <>
      <GridFour className="size-3.5" aria-hidden />
      {msg("artifacts.overview.tab")}
    </>
  ),
  Body: () => null,
};
