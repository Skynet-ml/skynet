"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Table } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

/** The Data tab, one per dataset (id `data:<id>`). A stub for now: the dataset view comes in a later issue. */
export const dataTab: TabView = {
  name: ({ tab }: TabProps) =>
    tab.ref ? formatMsg("artifacts.data_tab.named", { ref: tab.ref }) : msg("artifacts.data_tab"),
  Label: ({ tab }: TabProps) => (
    <>
      <Table className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">{msg("artifacts.data_tab")}</span>
      {tab.ref && (
        <bdi className="min-w-0 truncate font-mono text-muted-foreground" dir="ltr">
          {tab.ref}
        </bdi>
      )}
    </>
  ),
  Body: () => (
    <div className="flex min-h-0 flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
      {msg("artifacts.data_tab.placeholder")}
    </div>
  ),
};
