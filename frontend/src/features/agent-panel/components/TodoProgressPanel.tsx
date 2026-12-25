"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";

import { CheckCircle } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { InlineMarkdown } from "@/shared/ui/agent/message-markdown";
import type { AgentMessage, TodoList, TodoStep } from "@/shared/ui/agent/types";

import { todoAllDone, todoRowState, todoTitle, todoWindow } from "../lib/todo-view";

const STATUS_KEYS = {
  pending: "agent.cli.todo_status.pending",
  in_progress: "agent.cli.todo_status.in_progress",
  stopped: "agent.cli.todo_status.stopped",
  completed: "agent.cli.todo_status.completed",
} as const;

/** The chat's latest to-do list: each update replaces the last, live or saved. An empty list clears it. */
function latestTodosAt(messages: readonly AgentMessage[]): { todos: TodoList; at: number } | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const todos = messages[i]?.todos;
    if (todos) return todos.steps.length > 0 ? { todos, at: i } : null;
  }
  return null;
}

/**
 * The turn of the latest to-do list: the user's message before the list, up to
 * the user's next message. Empty when the chat shows no list.
 */
export function listTurn(messages: readonly AgentMessage[]): readonly AgentMessage[] {
  const found = latestTodosAt(messages);
  if (!found) return [];
  const asks = (m: AgentMessage) => m.role === "user" && !m.hidden;
  const next = messages.findIndex((m, i) => i > found.at && asks(m));
  const start = messages.slice(0, found.at).findLastIndex(asks);
  return messages.slice(Math.max(0, start), next < 0 ? undefined : next);
}

/** What the plan shows now, or null when it is hidden. */
export interface PlanState {
  todos: TodoList;
  /** The list is from a turn before the user's latest message. */
  stale: boolean;
  /** The agent works on the list now: the running step spins. */
  working: boolean;
}

/**
 * When Claude's plan under the latest message shows. While the agent works,
 * it shows the latest list; a list from before the user's latest message
 * shows with a note, unless every step is done. When the turn ends the plan
 * goes, unless the turn was cut short with steps still open, or `tasks` of it
 * still run in the background. A finished turn's lone running last step then
 * shows as done.
 */
export function planState(
  messages: readonly AgentMessage[],
  streaming: boolean,
  tasks = 0,
): PlanState | null {
  const found = latestTodosAt(messages);
  if (!found) return null;
  let lastUser = -1;
  messages.forEach((m, i) => {
    // The app writes the hidden rows, such as the start of a background work's reply.
    if (m.role === "user" && !m.hidden) lastUser = i;
  });
  const thisTurn = found.at > lastUser;
  const steps = found.todos.steps;
  // Claude's app checks off a lone running last step when a turn ends
  // normally, so a finished turn's list with only that step open counts as done.
  const cutShort = found.todos.cutShort === true;
  const lastOpen =
    !cutShort && steps.at(-1)?.status === "in_progress" && todoAllDone(steps.slice(0, -1));
  const allDone = todoAllDone(steps) || ((!streaming || !thisTurn) && lastOpen);
  if (!streaming) {
    const stays = thisTurn && (tasks > 0 || (cutShort && !allDone));
    if (!stays) return null;
    const shown = lastOpen ? steps.map((s): TodoStep => ({ ...s, status: "completed" })) : steps;
    return { todos: { ...found.todos, steps: shown }, stale: false, working: false };
  }
  if (!thisTurn && allDone) return null;
  return { todos: found.todos, stale: !thisTurn, working: true };
}

/**
 * Claude's plan for the turn, docked under the latest message and above the
 * composer: the agent's intro, then the steps. It has no open or close
 * control; it comes and goes with the turn (see planState). GeneralistPanel
 * keys it by chat, so a chat switch starts with no motion.
 */
export function TodoProgressPanel({
  messages,
  streaming,
  waiting = false,
  tasks = 0,
  onOpenTasks,
  className,
}: {
  messages: readonly AgentMessage[];
  streaming: boolean;
  /** The turn waits for the user or for a compaction, so no step spins. */
  waiting?: boolean;
  /** The subagents and commands of the list's turn that still run (see listTurn). */
  tasks?: number;
  onOpenTasks?: () => void;
  className?: string;
}) {
  const reduce = useReducedMotion();
  const plan = planState(messages, streaming, tasks);
  const intro = plan?.todos.explanation.trim();
  const introId = React.useId();
  return (
    <AnimatePresence initial={false}>
      {plan && (
        <motion.div
          key="todo-plan"
          className={cn("overflow-hidden", className)}
          initial={reduce ? false : { opacity: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={reduce ? { opacity: 0, transition: { duration: 0 } } : { opacity: 0, height: 0 }}
          transition={{ duration: 0.2, ease: "easeOut" }}
        >
          <section
            aria-label={intro ? undefined : msg("agent.cli.todos")}
            aria-labelledby={intro ? introId : undefined}
            className="mb-1.5 flex flex-col gap-3 rounded-lg border border-border/60 bg-background px-3 py-3"
            data-testid="todo-progress"
          >
            {intro && (
              <h4
                id={introId}
                dir="auto"
                className="select-text text-sm font-medium text-foreground"
              >
                <InlineMarkdown content={intro} />
              </h4>
            )}
            <PlanSteps
              steps={plan.todos.steps}
              stale={plan.stale}
              live={plan.working && !plan.stale}
              waiting={waiting}
            />
            {tasks > 0 && onOpenTasks && (
              <button
                type="button"
                onClick={onOpenTasks}
                className="flex w-fit cursor-pointer items-center gap-2 rounded text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
              >
                <span className="flex w-4 justify-center">
                  <Spinner className="size-3" />
                </span>
                {formatMsg("agent.cli.todos_running", { count: tasks })}
              </button>
            )}
          </section>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** The step list, with a window of 12 steps around the current one for long plans. */
function PlanSteps({
  steps,
  stale,
  live,
  waiting,
}: {
  steps: readonly TodoStep[];
  stale: boolean;
  live: boolean;
  waiting: boolean;
}) {
  const view = todoWindow(steps);
  // The step that reads as current: the running ones, else the first open one.
  const running = view.visible.some((s) => s.status === "in_progress");
  const firstOpen = view.visible.findIndex((s) => s.status === "pending");
  return (
    <div className="flex flex-col gap-1">
      {stale && (
        <p className="select-text text-xs text-muted-foreground">{msg("agent.cli.plan_stale")}</p>
      )}
      {view.hiddenBefore > 0 && (
        <p className="ps-6 text-xs text-muted-foreground">
          {formatMsg("agent.cli.todos_earlier", { count: view.hiddenBefore })}
        </p>
      )}
      <ul role="list" className="flex select-text flex-col gap-1 text-[0.8125rem] leading-5">
        {view.visible.map((s, i) => {
          const current = s.status === "in_progress" || (!running && i === firstOpen);
          return (
            <li
              key={view.start + i}
              data-status={s.status}
              className={cn(
                "flex min-w-0 items-start gap-2",
                current ? "text-foreground" : "text-muted-foreground",
              )}
            >
              <StepMark step={s} live={live} waiting={waiting} />
              <span dir="auto" className="min-w-0 flex-1 wrap-anywhere">
                <InlineMarkdown content={todoTitle(s)} />
              </span>
            </li>
          );
        })}
      </ul>
      {view.openAfter > 0 && (
        <p className="ps-6 text-xs text-muted-foreground">
          {formatMsg("agent.cli.todos_more", { count: view.openAfter })}
        </p>
      )}
    </div>
  );
}

/** A step's mark: a filled check when done, a spinner while it runs, dots while it waits or when it stopped, else a ring. */
function StepMark({ step, live, waiting }: { step: TodoStep; live: boolean; waiting: boolean }) {
  const state = todoRowState(step, live);
  return (
    <span className="flex h-5 w-4 shrink-0 items-center justify-center">
      {state === "completed" ? (
        <CheckCircle aria-hidden="true" weight="fill" className="size-4 text-muted-foreground" />
      ) : state === "in_progress" && !waiting ? (
        <Spinner className="size-3.5 text-foreground" />
      ) : state !== "pending" ? (
        <span
          aria-hidden="true"
          data-step-held=""
          className="flex size-3.5 items-center justify-center gap-0.5 text-foreground"
        >
          <span className="size-[3px] rounded-full bg-current" />
          <span className="size-[3px] rounded-full bg-current" />
          <span className="size-[3px] rounded-full bg-current" />
        </span>
      ) : (
        <span
          aria-hidden="true"
          className="size-3.5 rounded-full border-[1.5px] border-current opacity-60"
        />
      )}
      <span className="sr-only">{msg(STATUS_KEYS[state])}</span>
    </span>
  );
}
