"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Pulse } from "@/shared/ui/icons";

import { JobsTab } from "../components/JobsTab";
import type { TabProps, TabView } from "./registry";

/** The Tasks tab: the chat's jobs and runs, with a dot when one ends unseen (SKY-1069). */
export const tasksTab: TabView = {
  name: () => msg("artifacts.jobs_tab.label"),
  Label: ({ ctx, active }: TabProps) => (
    <>
      <Pulse className="size-3.5" aria-hidden />
      {ctx.background.running > 0
        ? formatMsg("artifacts.jobs_tab.label_running", { count: ctx.background.running })
        : msg("artifacts.jobs_tab.label")}
      {ctx.background.dot && !active && (
        <span data-ended-dot className="size-1.5 rounded-full bg-primary">
          <span className="sr-only">{msg("artifacts.jobs_tab.ended")}</span>
        </span>
      )}
    </>
  ),
  Body: ({ ctx }: TabProps) => (
    <div className="flex min-h-0 flex-1 flex-col">
      <JobsTab
        jobs={ctx.background.jobs}
        runs={ctx.background.runs}
        detailId={ctx.jobDetail}
        onDetail={ctx.setJobDetail}
        onChanged={ctx.background.refresh}
      />
    </div>
  ),
};
