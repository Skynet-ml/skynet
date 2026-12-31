"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { formatElapsed, formatTimeLeft } from "@/shared/lib/formatters";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { CliLogo, cliLabel } from "@/shared/ui/cli-logo";
import { cnGrid } from "@/shared/ui/disclosure";
import { CaretDown, ChatText } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { groupSteps, secondsBetween } from "../lib/steps";
import type { WorkflowQuestion, WorkflowRun, WorkflowStep } from "../types";
import { AgentSays } from "./LiveText";
import { Markdown, StateMark, type MarkState } from "./parts";

const ENDED = ["completed", "stopped", "cancelled", "skipped"];

function stateOf(step: WorkflowStep, run: WorkflowRun): MarkState {
  if (step.status !== "running") return step.status;
  // A step that never finished ends with its run.
  if (ENDED.includes(run.status)) return "cancelled";
  if (step.kind === "ask") return "asks";
  return step.kind === "agent" || step.kind === "step" ? "running" : "waiting";
}

/** What the step is or waits for, in a few words. */
function stepNote(step: WorkflowStep, state: MarkState, question?: WorkflowQuestion) {
  if (state === "cancelled") return msg("workflows.state_cancelled");
  if (step.kind === "ask") {
    if (question?.answer) return msg("workflows.you_chose", { choice: question.answer.value });
    return msg(state === "asks" ? "workflows.asks_you" : "workflows.asked_you");
  }
  if (state === "waiting") {
    if (step.kind === "sleep" && step.wakesAt) {
      const left = Math.max(0, (Date.parse(step.wakesAt) - Date.now()) / 1000);
      return msg("workflows.wakes_in", { time: formatTimeLeft(left, getActiveLocale()) });
    }
    if (step.kind === "queue" && step.ahead) return msg("workflows.queued", { n: step.ahead });
    if (step.kind === "wait" && step.detail) return step.detail;
  }
  return step.kind === "step" || step.kind === "agent" ? null : msg(`workflows.kind_${step.kind}`);
}

/** The steps of a run in the order they started, on a line of round marks. */
export function RunSteps({
  run,
  steps,
  questions,
  runs,
  onOpenChat,
  onOpenRun,
}: {
  run: WorkflowRun;
  steps: WorkflowStep[];
  questions: WorkflowQuestion[];
  /** The runs that the steps started. */
  runs: WorkflowRun[];
  onOpenChat: (chatId: string) => void;
  onOpenRun: (runId: string) => void;
}) {
  // Only what the user opened or closed; the rest follows the state of the step.
  const [toggled, setToggled] = React.useState<Record<string, boolean>>({});
  const groups = groupSteps(steps);
  const lastSaid = groups.flat().findLast((step) => step.output && step.status === "completed");

  // The foot of a paused run already says why its step failed.
  const shows = (step: WorkflowStep) => step.status === "failed" && step.detail !== run.detail;

  const row = (step: WorkflowStep, last: boolean) => (
    <StepRow
      key={step.name}
      step={step}
      state={stateOf(step, run)}
      question={questions.find((question) => question.name === step.name)}
      last={last}
      open={toggled[step.name] ?? (shows(step) || step === lastSaid)}
      onToggle={(open) => setToggled((all) => ({ ...all, [step.name]: open }))}
      runs={runs.filter((child) => child.parentStep === step.name)}
      onOpenChat={onOpenChat}
      onOpenRun={onOpenRun}
    />
  );
  // A run whose step does not show still belongs here.
  const others = runs.filter((child) => !steps.some((step) => step.name === child.parentStep));

  return (
    <ol aria-label={msg("workflows.steps")} className="flex flex-col px-4 py-3">
      {groups.map((group, n) => {
        const last = n === groups.length - 1;
        const [first] = group;
        if (group.length === 1 && first) return row(first, last);
        return (
          <li key={first?.name} className="relative">
            {!last && <Rail />}
            <p className="ps-7.5 pt-2 pb-1 text-xs text-muted-foreground">
              {msg("workflows.parallel", { n: group.length })}
            </p>
            <ol className="ps-7.5">{group.map((step, k) => row(step, k === group.length - 1))}</ol>
          </li>
        );
      })}
      {others.length > 0 && (
        <li>
          <NestedRuns runs={others} onOpen={onOpenRun} />
        </li>
      )}
    </ol>
  );
}

/** The line from one mark to the next. */
const Rail = ({ className }: { className?: string }) => (
  <span
    aria-hidden
    className={cn("absolute start-[calc(0.625rem-0.5px)] top-0 bottom-0 w-px bg-border", className)}
  />
);

function StepRow({
  step,
  state,
  question,
  last,
  open,
  onToggle,
  runs,
  onOpenChat,
  onOpenRun,
}: {
  step: WorkflowStep;
  state: MarkState;
  question?: WorkflowQuestion;
  last: boolean;
  open: boolean;
  onToggle: (open: boolean) => void;
  runs: WorkflowRun[];
  onOpenChat: (chatId: string) => void;
  onOpenRun: (runId: string) => void;
}) {
  const id = React.useId();
  const reason = question?.answer?.reason;
  const failure = step.status === "failed" ? step.detail : undefined;
  const hasBody = Boolean(step.output || reason || failure);
  const note = stepNote(step, state, question);
  const head = (
    <>
      <StateMark state={state} label={msg(`workflows.state_${state}`)} />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="flex min-w-0 items-baseline gap-2">
          <bdi className="min-w-0 text-sm font-medium break-words">{step.name}</bdi>
          {step.attempts > 1 && (
            <span className="shrink-0 text-xs text-muted-foreground">
              {msg("workflows.attempt", { n: step.attempts })}
            </span>
          )}
          <span className="ms-auto shrink-0 text-xs text-muted-foreground tabular-nums">
            {(step.endedAt || state !== "cancelled") &&
              formatElapsed(secondsBetween(step.startedAt, step.endedAt))}
          </span>
        </span>
        {(note || step.agent?.cli) && (
          <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
            {step.agent?.cli && (
              <>
                <CliLogo cli={step.agent.cli} size={14} />
                <bdi>{cliLabel(step.agent.cli)}</bdi>
              </>
            )}
            {note && (
              <span dir="auto" className="min-w-0 break-words">
                {note}
              </span>
            )}
          </span>
        )}
      </span>
    </>
  );
  const headClass = "flex min-w-0 flex-1 items-start gap-2.5 py-2 text-start max-lg:min-h-11";

  return (
    <li className="relative">
      {!last && <Rail className="top-8 -bottom-1" />}
      <div className="flex items-start gap-1">
        {hasBody ? (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={id}
            onClick={() => onToggle(!open)}
            className={cn(
              headClass,
              "cursor-pointer focus-visible:outline-2 focus-visible:outline-ring",
            )}
          >
            {head}
            <CaretDown
              aria-hidden
              className={cn(
                "mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform duration-150",
                open && "rotate-180",
              )}
            />
          </button>
        ) : (
          // The empty end keeps the times of all rows in one column.
          <div className={cn(headClass, "pe-6.5")}>{head}</div>
        )}
      </div>
      {hasBody && (
        <div id={id} className={cnGrid(open)} inert={!open}>
          <div className="overflow-hidden">
            <div className="flex flex-col gap-2 ps-7.5 pe-2 pb-3">
              {failure && (
                <p dir="auto" className="text-sm break-words text-[var(--danger)]">
                  {failure}
                </p>
              )}
              {reason && (
                <p dir="auto" className="text-sm break-words">
                  {reason}
                </p>
              )}
              {step.output && <Markdown>{step.output}</Markdown>}
            </div>
          </div>
        </div>
      )}
      {runs.length > 0 && <NestedRuns runs={runs} onOpen={onOpenRun} />}
      {step.agent && state === "running" && <AgentSays chatId={step.agent.chatId} />}
      {step.agent && (state === "running" || open) && (
        <ChatLink chatId={step.agent.chatId} live={state === "running"} onOpen={onOpenChat} />
      )}
    </li>
  );
}

/** The runs that a step started. */
function NestedRuns({ runs, onOpen }: { runs: WorkflowRun[]; onOpen: (runId: string) => void }) {
  return (
    <ul aria-label={msg("workflows.nested")} className="flex flex-col ps-7.5 pb-2">
      {runs.map((run) => (
        <li key={run.id}>
          <button
            type="button"
            onClick={() => onOpen(run.id)}
            className="flex w-full cursor-pointer items-start gap-2 py-1.5 text-start text-sm hover:bg-accent/55 focus-visible:outline-2 focus-visible:outline-ring max-lg:min-h-11"
          >
            <StateMark state={run.status} label={msg(`workflows.state_${run.status}`)} />
            <span className="flex min-w-0 flex-1 flex-col">
              <bdi className="break-words">{run.title}</bdi>
              <bdi className="truncate text-xs text-muted-foreground">{run.step ?? run.workflow}</bdi>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function ChatLink({
  chatId,
  live,
  onOpen,
}: {
  chatId: string;
  live: boolean;
  onOpen: (chatId: string) => void;
}) {
  return (
    <div className="ps-5 pb-2">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="text-muted-foreground max-lg:min-h-11"
        onClick={() => onOpen(chatId)}
      >
        <ChatText aria-hidden />
        {msg(live ? "workflows.watch" : "workflows.open_chat")}
      </Button>
    </div>
  );
}
