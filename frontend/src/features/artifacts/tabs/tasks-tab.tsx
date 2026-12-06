"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Pulse } from "@/shared/ui/icons";

import { JobsTab } from "../components/JobsTab";
import { askAgent } from "./empty-state";
import type { TabProps, TabView } from "./registry";

/** The Tasks tab: the chat's jobs and runs in one list, with a dot when one ends unseen (SKY-1069, SKY-1154). */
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
  Body: ({ ctx }: TabProps) =>
    // A hosted chat's jobs and runs live on the host, not here, so an empty list says
    // nothing about them and must not offer a paid ask action.
    ctx.chatKey !== null && ctx.conversationId === null ? (
      <p data-hosted className="p-4 text-sm text-muted-foreground">
        {msg("artifacts.jobs_tab.hosted")}
      </p>
    ) : (
      <div className="flex min-h-0 flex-1 flex-col">
        <JobsTab
          // A new chat gets a fresh filter; a blank chat that becomes a chat keeps it.
          key={ctx.paneChat}
          jobs={ctx.background.jobs}
          runs={ctx.background.runs}
          detailId={ctx.jobDetail}
          onDetail={ctx.setJobDetail}
          onChanged={ctx.background.refresh}
          onAskAgent={askAgent(ctx, "tasks", () => msg("artifacts.jobs_tab.empty.ask_prompt"))}
          askUsed={ctx.asked.has("tasks")}
          loaded={ctx.background.loaded}
          error={ctx.background.error}
        />
      </div>
    ),
};
