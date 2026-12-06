"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Pulse } from "@/shared/ui/icons";

import { JobsTab } from "../components/JobsTab";
import type { TabContext, TabProps, TabView } from "./registry";

/**
 * Send a prompt to the chat's agent and show the chat, for an empty tab's action.
 *
 * Args:
 *   ctx: The pane's context.
 *   prompt: The prompt for the agent.
 *
 * Returns:
 *   The action, or undefined when the pane cannot reach the agent. The action sends
 *   once; a second call does nothing, so a double click sends one paid turn.
 */
export function askAgent(ctx: TabContext, prompt: () => string): (() => void) | undefined {
  const send = ctx.onSendError;
  if (!send) return undefined;
  let sent = false;
  return () => {
    if (sent) return;
    sent = true;
    send(prompt());
    ctx.onShowChat?.();
  };
}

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
  Body: ({ ctx }: TabProps) => (
    <div className="flex min-h-0 flex-1 flex-col">
      <JobsTab
        jobs={ctx.background.jobs}
        runs={ctx.background.runs}
        detailId={ctx.jobDetail}
        onDetail={ctx.setJobDetail}
        onChanged={ctx.background.refresh}
        onAskAgent={askAgent(ctx, () => msg("artifacts.jobs_tab.empty.ask_prompt"))}
        loaded={ctx.background.loaded}
        error={ctx.background.error}
      />
    </div>
  ),
};
