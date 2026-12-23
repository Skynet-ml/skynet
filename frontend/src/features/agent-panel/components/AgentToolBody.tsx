"use client";

import * as React from "react";
import { ArrowSquareOut, Square } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { subagentEnd, type BackgroundState, type SubagentItem } from "@/shared/lib/subagent-transcript";
import { cn } from "@/shared/lib/utils";
import type { AgentToolCall } from "@/shared/ui/agent/types";

import { subagentReport, type WaitedAgent } from "../lib/agent-results";
import { isBlank } from "../lib/entry-format";
import { parseJsonText } from "../lib/native-tool-view";
import { FoldedRows } from "./EntryRow";
import { Section, ToolProse } from "./ToolProse";

/** The chat's subagents, newest first; a wait or message row reads the agents it is about here. */
export const SubagentItemsContext = React.createContext<readonly SubagentItem[]>([]);

const STATES = {
  running: { label: "agent.subagents.status.running", tone: "text-[var(--status-running)]" },
  done: { label: "agent.subagents.status.done", tone: "text-[var(--status-success)]" },
  failed: { label: "agent.subagents.status.failed", tone: "text-[var(--status-failed)]" },
  stopped: { label: "agent.subagents.status.stopped", tone: "text-[var(--status-cancelled)]" },
} as const;

function AgentState({ state }: { state: BackgroundState }) {
  return (
    <span className={cn("shrink-0 text-[0.6875rem]", STATES[state].tone)}>{msg(STATES[state].label)}</span>
  );
}

/** A text that an agent wrote or got: prose, or rows when it is JSON. */
function AgentText({ text }: { text: string }) {
  const data = parseJsonText(text);
  if (!data) return <ToolProse text={text} />;
  if (isBlank(data)) return <p className="text-muted-foreground/60">—</p>;
  const entries = Array.isArray(data)
    ? data.map((item, i) => [`${i + 1}`, item] as [string, unknown])
    : Object.entries(data);
  return (
    <dl className="space-y-1.5">
      <FoldedRows entries={entries} tidy />
    </dl>
  );
}

/** An agent's report, or a plain line that says why there is none. */
function Report({ text, state }: { text: string; state: BackgroundState | null }) {
  if (text) return <AgentText text={text} />;
  // The state already tells that a stopped agent gave no report.
  if (state === "stopped") return null;
  return (
    <p className="text-muted-foreground/70">
      {msg(state === "running" ? "agent.subagent.no_result_yet" : "agent.subagent.result_unavailable")}
    </p>
  );
}

/** A subagent's body: its state, its task, its steps and its report. */
export function SubagentBody({
  call,
  task,
  nested,
  showReport,
}: {
  call: AgentToolCall;
  task: string;
  nested?: React.ReactNode;
  /** Off when the row shows the result itself: an error, or data in place of a text. */
  showReport: boolean;
}) {
  const { status } = subagentEnd(call);
  const report = subagentReport(call);
  // Only a background agent's report can go missing; another agent that gave none has no result.
  const hasReport = report !== "" || status === "running" || call.payload?.background === true;
  return (
    <div className="flex min-w-0 flex-col gap-2.5" data-testid="tool-native-subagent">
      <AgentState state={status} />
      {task && (
        <Section label={msg("agent.tool.section.task")}>
          <AgentText text={task} />
        </Section>
      )}
      {nested && (
        <Section label={msg("agent.tool.section.steps")}>
          <div className="flex flex-col gap-0.5">{nested}</div>
        </Section>
      )}
      {showReport && hasReport && status !== "stopped" && (
        <Section label={msg("auto.features.agent.panel.components.toolcallrow.literal.5")}>
          <Report text={report} state={status} />
        </Section>
      )}
    </div>
  );
}

/** The quiet foot of a subagent's body: stop it, or open its own chat. */
export function SubagentActions({
  title,
  onStop,
  onOpen,
}: {
  title: string;
  onStop?: () => void;
  onOpen?: () => void;
}) {
  const action =
    "inline-flex cursor-pointer items-center gap-1 text-[0.6875rem] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline";
  return (
    <div className="flex items-center gap-3">
      {onOpen && (
        <button
          type="button"
          onClick={onOpen}
          aria-label={formatMsg("agent.subagents.open_named", { title })}
          className={action}
        >
          <ArrowSquareOut className="size-3 rtl:-scale-x-100" aria-hidden="true" />
          {msg("agent.subagents.open")}
        </button>
      )}
      {onStop && (
        <button
          type="button"
          onClick={onStop}
          aria-label={formatMsg("agent.subagent.stop_named", { title })}
          className={action}
        >
          <Square className="size-3" aria-hidden="true" />
          {msg("agent.subagent.stop")}
        </button>
      )}
    </div>
  );
}

/** The agents of a wait or result call, each with its state and its whole report. */
export function WaitedAgentsBody({
  agents,
  note,
  lost,
  nameShown,
}: {
  agents: readonly WaitedAgent[];
  note: string;
  /** The wait finished and its result told nothing, so a report that is missing did not arrive. */
  lost: boolean;
  /** The line above names the one agent of this wait. */
  nameShown: boolean;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="tool-native-agents">
      {note && <AgentText text={note} />}
      <ul className="flex min-w-0 flex-col gap-3">
        {agents.map((agent, i) => (
          <li key={i} className="flex min-w-0 flex-col gap-1">
            <div className="flex min-w-0 items-baseline gap-2">
              {!nameShown && (
                <span dir="auto" className="min-w-0 truncate text-[0.8125rem] font-medium text-foreground">
                  {agent.name || msg("agent.subagents.unnamed")}
                </span>
              )}
              {!agent.name && agent.id && (
                <bdi dir="ltr" className="min-w-0 truncate font-mono text-[0.6875rem]">
                  {agent.id}
                </bdi>
              )}
              {agent.state && <AgentState state={agent.state} />}
            </div>
            {(agent.report || agent.state === "running" || (lost && !agent.rest)) && (
              <Report text={agent.report} state={agent.state} />
            )}
            {agent.rest && <AgentText text={agent.rest} />}
          </li>
        ))}
      </ul>
    </div>
  );
}

// A host's bare word for "it went out", which a sent message already says.
const SENT_RE = /^(ok|okay|done|sent|success)[.!]?$/i;

/** What came of a message; empty when it only says that the message went out, or repeats it. */
export function messageStatus({ text, outcome, failed }: { text: string; outcome: string; failed: boolean }): string {
  const told = outcome.trim();
  return !failed && (SENT_RE.test(told) || told === text.trim()) ? "" : told;
}

/**
 * A message to an agent: its text in a quiet block, and what came of it as a
 * status line. A part is empty when the line above shows it or it says nothing new.
 */
export function MessageBody({
  to,
  text,
  status,
  failed,
}: {
  to: string;
  text: string;
  status: string;
  failed: boolean;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5" data-testid="tool-native-message">
      {to && (
        <div dir="auto" className="font-medium">
          {formatMsg("agent.tool.message_to", { name: to })}
        </div>
      )}
      {text.trim() && (
        <div className="rounded-md border border-border/50 bg-muted/30 px-2.5 py-1.5">
          <AgentText text={text} />
        </div>
      )}
      {status && (
        <div
          dir="auto"
          className={cn(
            "text-[0.6875rem] wrap-anywhere",
            failed ? "text-[var(--status-failed)]" : "text-muted-foreground/70",
          )}
        >
          {parseJsonText(status) ? <AgentText text={status} /> : status}
        </div>
      )}
    </div>
  );
}
