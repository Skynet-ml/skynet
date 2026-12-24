"use client";

import * as React from "react";

import { msg, type MessageKey } from "@/shared/lib/messages";
import { backgroundReasonLabel, type BackgroundState } from "@/shared/lib/subagent-transcript";

/** How the chat and the sidebar name and color each state of background work. */
export const BACKGROUND_STATES: Record<BackgroundState, { label: MessageKey; color: string }> = {
  running: { label: "agent.subagents.status.running", color: "var(--status-running)" },
  done: { label: "agent.subagents.status.done", color: "var(--status-success)" },
  failed: { label: "agent.subagents.status.failed", color: "var(--status-failed)" },
  stopped: { label: "agent.subagents.status.stopped", color: "var(--status-cancelled)" },
  lost: { label: "agent.subagents.status.lost", color: "var(--status-cancelled)" },
};

/** A quiet middle dot between two facts. */
export function FactDot() {
  return (
    <span aria-hidden="true" className="shrink-0 text-muted-foreground/50">
      ·
    </span>
  );
}

/** The state of background work, and why it ended when the state does not say it. */
export function BackgroundStateLabel({
  state,
  reason = null,
  colored = false,
}: {
  state: BackgroundState;
  reason?: string | null;
  /** On where no status dot stands beside the label. */
  colored?: boolean;
}) {
  // A later real end can keep the reason of an older lost end.
  const why = state === "lost" ? backgroundReasonLabel(reason) : null;
  return (
    <>
      <span data-state-label={state} style={colored ? { color: BACKGROUND_STATES[state].color } : undefined}>
        {msg(BACKGROUND_STATES[state].label)}
      </span>
      {why && (
        <>
          <FactDot />
          <span data-reason>{msg(why)}</span>
        </>
      )}
    </>
  );
}
