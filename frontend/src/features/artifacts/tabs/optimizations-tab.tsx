"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { ChartLineUp } from "@/shared/ui/icons";

import { JobsTab } from "../components/JobsTab";
import { isActiveRun } from "../hooks/use-artifact-jobs";
import type { TabProps, TabView } from "./registry";

/**
 * Show the optimization runs that this chat started.
 *
 * Args:
 *   ctx: The pane's context.
 */
function OptimizationsBody({ ctx }: TabProps) {
  // A hosted chat's runs live on the host, not here, so an empty list says nothing about them.
  if (ctx.chatKey !== null && ctx.conversationId === null)
    return (
      <p data-hosted className="p-4 text-sm text-muted-foreground">
        {msg("artifacts.optimizations_tab.hosted")}
      </p>
    );
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <JobsTab
        key={ctx.paneChat}
        only="optimizations"
        jobs={ctx.background.jobs}
        runs={ctx.background.runs}
        detailId={null}
        onDetail={() => {}}
        onChanged={ctx.background.refresh}
        loaded={ctx.background.loaded}
        visible={ctx.shown}
        error={ctx.background.error}
      />
    </div>
  );
}

/** The Optimizations tab: the chat's optimization runs, apart from its background tasks, with a dot when a run ends unseen. */
export const optimizationsTab: TabView = {
  name: () => msg("artifacts.optimizations_tab.label"),
  Label: ({ ctx, active }: TabProps) => {
    const running = ctx.background.runs.filter(isActiveRun).length;
    return (
      <>
        <ChartLineUp className="size-3.5" aria-hidden />
        {running > 0
          ? formatMsg("artifacts.optimizations_tab.label_running", { count: running })
          : msg("artifacts.optimizations_tab.label")}
        {ctx.background.runsDot && !active && (
          <span data-ended-dot className="size-1.5 bg-[var(--status-running)]">
            <span className="sr-only">{msg("artifacts.optimizations_tab.ended")}</span>
          </span>
        )}
      </>
    );
  },
  Body: OptimizationsBody,
};
