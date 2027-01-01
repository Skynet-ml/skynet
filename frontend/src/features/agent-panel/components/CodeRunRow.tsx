"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { CaretRight } from "@/shared/ui/icons";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import { MessageMarkdown } from "@/shared/ui/agent/lazy-message-markdown";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import { cn } from "@/shared/lib/utils";

import { SHOWN_CALLS, codeOf, codeRunOutcome, isCodeRun, openCalls } from "../lib/code-run";
import { getCallLabel, getToolMeta } from "../lib/tool-meta";
import { ResultBody, ToolCallRow, formatElapsed, useElapsedMs } from "./ToolCallRow";
import { Section } from "./ToolProse";

/** What the row says of a script that did not finish by itself. */
const STATE_TEXT = {
  refused: "agent.code_run.refused",
  declined: "agent.code_run.declined",
  time: "agent.code_run.time",
  limit: "agent.code_run.limit",
} as const;

interface CallRowProps {
  call: AgentToolCall;
  /** The own calls of each script and subagent, by its id. */
  childCalls: ReadonlyMap<string, AgentToolCall[]>;
  /** The calls that wait for the user's approval. */
  pendingApprovalIds: ReadonlySet<string>;
  summaryOf: (call: AgentToolCall) => string | null;
  /** The background shell that a call started, as the Background tab lists it. */
  shellOf?: (call: AgentToolCall) => React.ComponentProps<typeof ToolCallRow>["shell"];
  /** The action that stops a subagent, or undefined when none can. */
  onStopOf?: (call: AgentToolCall) => (() => void) | undefined;
  /** The action that opens a subagent's own chat, or undefined. */
  onOpenOf?: (call: AgentToolCall) => (() => void) | undefined;
  /** Draws one call of a script as the chat draws it outside a script, with its card. */
  renderScriptCall?: (call: AgentToolCall) => React.ReactNode;
  /** Whether a script's call stays below its line after the script ends. */
  stands?: (call: AgentToolCall) => boolean;
  /** Whether a script's call draws a card, which never folds away. */
  isCard?: (call: AgentToolCall) => boolean;
}

/** One call's row, with the calls inside it as rows of the same kind. */
export function CallRow({ call, ...rest }: CallRowProps) {
  const { childCalls, pendingApprovalIds, summaryOf, shellOf, onStopOf, onOpenOf } = rest;
  const own = childCalls.get(call.id);
  const row = (c: AgentToolCall) => <CallRow key={c.id} call={c} {...rest} />;
  if (isCodeRun(call)) {
    return (
      <CodeRunRow
        call={call}
        calls={own ?? []}
        renderCall={rest.renderScriptCall ?? row}
        stands={rest.stands}
        isCard={rest.isCard}
      />
    );
  }
  return (
    <ToolCallRow
      call={call}
      summary={summaryOf(call)}
      awaitingApproval={pendingApprovalIds.has(call.id)}
      nested={own?.map(row)}
      subagentCalls={own}
      shell={shellOf?.(call)}
      onStop={onStopOf?.(call)}
      onOpen={onOpenOf?.(call)}
    />
  );
}

interface CodeRunRowProps {
  call: AgentToolCall;
  /** The calls that the script made, in the order they started. */
  calls: readonly AgentToolCall[];
  /** Draws one of those calls as its normal row, or returns null when the chat shows nothing for it. */
  renderCall: (call: AgentToolCall) => React.ReactNode;
  stands?: (call: AgentToolCall) => boolean;
  isCard?: (call: AgentToolCall) => boolean;
}

/**
 * One script of the agent as a step. While it runs, its latest calls show
 * below the line with no click, so calls that run together are visible. Its
 * changes and cards stay there after it ends. The open row has the code behind
 * its own control, the other calls and the result.
 */
export function CodeRunRow({ call, calls, renderCall, stands, isCard }: CodeRunRowProps) {
  const running = call.status === "running";
  const elapsed = useElapsedMs(call);
  // The chat draws nothing for some calls, such as a write that a later one replaced.
  const rows = new Map(calls.map((c) => [c.id, renderCall(c)]));
  const drawn = calls.filter((c) => rows.get(c.id) !== null);
  const open = openCalls(drawn, running, stands, isCard);
  const folded = drawn.filter((c) => !open.includes(c));
  const code = codeOf(call.payload?.arguments);
  const outcome = running ? null : codeRunOutcome(call);
  // The count is the rows here plus the hidden calls that `more` names, so the reader can add it up.
  // It shows only when no other call is hidden: after the end the script's own report says so, and
  // while it runs the backend hides none below the limit.
  const exact = outcome ? outcome.calls !== null : calls.length < SHOWN_CALLS;
  const hidden = outcome ? outcome.more.changes + outcome.more.reads : 0;
  const total = exact ? drawn.length + hidden : 0;
  const more = [
    outcome?.more.changes && formatMsg("agent.code_run.more_changes", { count: outcome.more.changes }),
    outcome?.more.reads && formatMsg("agent.code_run.more_reads", { count: outcome.more.reads }),
  ].filter(Boolean);
  const note = outcome && outcome.state in STATE_TEXT
    ? msg(STATE_TEXT[outcome.state as keyof typeof STATE_TEXT])
    : "";
  const list = (shown: readonly AgentToolCall[]) => (
    <div
      role="group"
      aria-label={msg("agent.code_run.calls_label")}
      className="flex min-w-0 flex-col gap-0.5"
    >
      {shown.map((c) => (
        <React.Fragment key={c.id}>{rows.get(c.id)}</React.Fragment>
      ))}
    </div>
  );
  return (
    <>
      <StepRow
        icon={getToolMeta(call.tool).icon}
        label={getCallLabel(call)}
        detail={call.reason && <span title={call.reason}>{call.reason}</span>}
        status={call.status}
        errorLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.7")}
        marks={
          <>
            {total > 0 && (
              <span className="shrink-0 tabular-nums opacity-70">
                {formatMsg("agent.code_run.calls", { count: total })}
              </span>
            )}
            {elapsed !== null && (
              <span className="shrink-0 tabular-nums opacity-70">{formatElapsed(elapsed)}</span>
            )}
            {call.payload?.stopped === true && (
              <span className="shrink-0 opacity-70">{msg("agent.subagents.status.stopped")}</span>
            )}
          </>
        }
      >
        {code && <CodeFold code={code} />}
        {folded.length > 0 && list(folded)}
        {more.length > 0 && <div className="opacity-70">{more.join(" · ")}</div>}
        {note && <div>{note}</div>}
        {outcome?.error && (
          <Section label={msg("auto.features.agent.panel.components.toolcallrow.literal.4")}>
            <ResultBody result={outcome.error} isError />
          </Section>
        )}
        {outcome && outcome.output.length > 0 && (
          <Section label={msg("auto.features.agent.panel.components.toolcallrow.literal.5")}>
            <div className="flex min-w-0 flex-col gap-1.5">
              {outcome.output.map((part, i) => (
                <ResultBody key={i} result={part} isError={false} />
              ))}
            </div>
          </Section>
        )}
        {outcome?.cut && <div className="opacity-70">{msg("agent.code_run.cut")}</div>}
      </StepRow>
      {open.length > 0 && <div className="pb-2 pe-1 ps-5.5 pt-0.5">{list(open)}</div>}
    </>
  );
}

/** The script's code, closed until the reader asks for it. */
function CodeFold({ code }: { code: string }) {
  const [open, setOpen] = React.useState(false);
  // A longer fence than any run of backticks in the code keeps the code in one block.
  const longest = Math.max(2, ...Array.from(code.matchAll(/`+/g), (run) => run[0].length));
  const fence = "`".repeat(longest + 1);
  return (
    <div className="min-w-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex cursor-pointer items-center gap-1 text-[0.6875rem]/[1.55] font-medium text-muted-foreground/70 transition-colors hover:text-foreground"
      >
        {msg("shared.agent.code_label")}
        <CaretRight
          className={cn(
            "size-3 transition-transform motion-reduce:transition-none",
            open ? "rotate-90" : "rtl:rotate-180",
          )}
          aria-hidden="true"
        />
      </button>
      {open && (
        // The code is already here, so it shows plain until the Markdown code loads.
        <React.Suspense
          fallback={
            <pre dir="ltr" className="overflow-x-auto p-3 text-left font-mono text-xs">
              {code}
            </pre>
          }
        >
          <MessageMarkdown content={`${fence}js\n${code}\n${fence}`} />
        </React.Suspense>
      )}
    </div>
  );
}
