"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Pulse } from "@/shared/ui/icons";

import { JobsTab } from "../components/JobsTab";
import { isActiveJob } from "../hooks/use-artifact-jobs";
import { isInstance, type TabProps, type TabView } from "./registry";

/**
 * Show the chat's background jobs. The first Tasks tab shares the open job with the pane,
 * which a job's notice sets; an extra Tasks tab keeps its own.
 *
 * Args:
 *   ctx: The pane's context.
 *   tab: The opened tab.
 */
function TasksBody({ ctx, tab }: TabProps) {
  const [ownDetail, setOwnDetail] = React.useState<string | null>(null);
  const extra = isInstance(tab.id);
  // A hosted chat's jobs and runs live on the host, not here, so an empty list says
  // nothing about them.
  if (ctx.chatKey !== null && ctx.conversationId === null)
    return (
      <p data-hosted className="p-4 text-sm text-muted-foreground">
        {msg("artifacts.jobs_tab.hosted")}
      </p>
    );
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <JobsTab
        // A new chat gets a fresh list state; a blank chat that becomes a chat keeps it.
        key={ctx.paneChat}
        only="jobs"
        jobs={ctx.background.jobs}
        runs={ctx.background.runs}
        detailId={extra ? ownDetail : ctx.jobDetail}
        onDetail={extra ? setOwnDetail : ctx.setJobDetail}
        onChanged={ctx.background.refresh}
        loaded={ctx.background.loaded}
        visible={ctx.shown}
        error={ctx.background.error}
      />
    </div>
  );
}

/** The Tasks tab: the chat's background jobs, with a dot when a job ends unseen (SKY-1069, SKY-1154). */
export const tasksTab: TabView = {
  name: () => msg("artifacts.jobs_tab.label"),
  Label: ({ ctx, active }: TabProps) => {
    const running = ctx.background.jobs.filter(isActiveJob).length;
    return (
      <>
        <Pulse className="size-3.5" aria-hidden />
        {running > 0
          ? formatMsg("artifacts.jobs_tab.label_running", { count: running })
          : msg("artifacts.jobs_tab.label")}
        {ctx.background.jobsDot && !active && (
          <span data-ended-dot className="size-1.5 bg-[var(--status-running)]">
            <span className="sr-only">{msg("artifacts.jobs_tab.ended")}</span>
          </span>
        )}
      </>
    );
  },
  Body: TasksBody,
};
