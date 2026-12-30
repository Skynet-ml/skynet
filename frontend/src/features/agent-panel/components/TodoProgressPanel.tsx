"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";

import { IconSwap } from "@/shared/ui/icon-swap";
import { CheckCircle } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { InlineMarkdown } from "@/shared/ui/agent/message-markdown";
import type { AgentMessage, TodoStep } from "@/shared/ui/agent/types";

import { planState, todoRowState, todoTitle, todoWindow } from "../lib/todo-view";

const STATUS_KEYS = {
  pending: "agent.cli.todo_status.pending",
  in_progress: "agent.cli.todo_status.in_progress",
  stopped: "agent.cli.todo_status.stopped",
  completed: "agent.cli.todo_status.completed",
} as const;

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
          initial={reduce ? false : { opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={reduce ? { opacity: 0, transition: { duration: 0 } } : { opacity: 0, height: 0 }}
          transition={{ duration: 0.2, ease: "easeOut" }}
        >
          <section
            aria-label={intro ? undefined : msg("agent.cli.todos")}
            aria-labelledby={intro ? introId : undefined}
            className="mb-1.5 flex flex-col gap-3 rounded-soft border border-border/60 bg-background px-3 py-3"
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
                  <Spinner now className="size-3" />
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
      <IconSwap id={waiting && state === "in_progress" ? "held" : state}>
        {state === "completed" ? (
          <CheckCircle aria-hidden="true" weight="fill" className="size-4 text-muted-foreground" />
        ) : state === "in_progress" && !waiting ? (
          <Spinner now className="size-3.5 text-foreground" />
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
      </IconSwap>
      <span className="sr-only">{msg(STATUS_KEYS[state])}</span>
    </span>
  );
}
