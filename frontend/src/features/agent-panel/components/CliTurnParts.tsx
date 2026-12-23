"use client";

import * as React from "react";
import { CaretDown, CaretUp, CheckCircle, Info, ListChecks, Play, Target, Warning, WarningCircle } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import type { AgentMessage, ProviderNotice, TodoList } from "@/shared/ui/agent/types";

import { noticeRecovered, trailingNotices } from "../lib/notice-order";
import {
  todoAllDone,
  todoCounterStep,
  todoCurrentIndex,
  todoFoldCount,
  todoRailFill,
  todoRowState,
  todoTitle,
} from "../lib/todo-view";
import { diffLineKinds } from "../lib/tool-row-stats";
import type { FileChange, GoalUpdate } from "../lib/types";

// The parts of a local CLI's turn that T3 Code shows and the agent's own turns
// lack: progress text, the to-do list, notices, file diffs, the goal and plan
// mode.

const CHANGE_KEYS = {
  add: "agent.cli.change.add",
  modify: "agent.cli.change.modify",
  delete: "agent.cli.change.delete",
  move: "agent.cli.change.move",
  copy: "agent.cli.change.copy",
} as const;

/** The file changes a local CLI's call reported at its end; none for any other call. */
export function fileChangesOf(payload: Record<string, unknown> | undefined): FileChange[] {
  const raw = payload?.changes;
  if (!Array.isArray(raw)) return [];
  // A stored change from an older or broken turn may miss fields; it must not break the chat.
  return raw.flatMap((c) => {
    if (typeof c !== "object" || c === null || typeof c.path !== "string") return [];
    const { path, change, diff, oldPath } = c as Partial<FileChange>;
    return [
      {
        path: path as string,
        change: typeof change === "string" ? change : "modify",
        diff: typeof diff === "string" ? diff : "",
        ...(typeof oldPath === "string" && oldPath ? { oldPath } : {}),
      },
    ];
  });
}

/** Each changed file with its kind of change and its unified diff, as T3 Code's file-change item. */
export function FileChangesList({ changes }: { changes: readonly FileChange[] }) {
  return (
    <ul className="flex min-w-0 flex-col gap-2" data-testid="cli-file-changes">
      {changes.map((c, i) => (
        <li key={`${c.path}:${i}`} className="min-w-0">
          <div className="flex min-w-0 items-baseline gap-2 text-[0.75rem]">
            <span className="shrink-0 text-muted-foreground/80">
              {c.change in CHANGE_KEYS ? msg(CHANGE_KEYS[c.change as keyof typeof CHANGE_KEYS]) : null}
            </span>
            <bdi dir="ltr" className="min-w-0 truncate font-mono text-foreground/90" title={c.path}>
              {c.oldPath ? `${c.oldPath} → ${c.path}` : c.path}
            </bdi>
          </div>
          {c.diff.trim() && <UnifiedDiff diff={c.diff} />}
        </li>
      ))}
    </ul>
  );
}

/** A unified diff's text with its added and removed lines colored. */
function UnifiedDiff({ diff }: { diff: string }) {
  const lines = diff.replace(/\n$/, "");
  const kinds = diffLineKinds(lines);
  return (
    <pre
      dir="ltr"
      tabIndex={0}
      className="mt-1 max-h-64 overflow-auto rounded-md border border-border/40 bg-background/70 py-1.5 font-mono text-[0.6875rem]/[1.55]"
    >
      {lines.split("\n").map((line, i) => (
        <div
          key={i}
          className={cn(
            "px-2.5 whitespace-pre",
            kinds[i] === "add"
              ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
              : kinds[i] === "remove"
                ? "bg-red-500/10 text-red-700 dark:text-red-300"
                : kinds[i] === "hunk"
                  ? "text-sky-700 dark:text-sky-300"
                  : "text-foreground/80",
          )}
        >
          {line || " "}
        </div>
      ))}
    </pre>
  );
}

/** Whether a turn has CLI parts to show, so an empty turn adds no wrapper and no gap. */
export function hasCliTurnParts(message: AgentMessage): boolean {
  return Boolean(
    commentaryOf(message) || message.todos?.steps.length || trailingNotices(message).length,
  );
}

/**
 * The turn's progress text as one block, for a turn saved before narration.
 * With narration, each part heads its own steps in the history instead.
 */
function commentaryOf(message: AgentMessage): string | undefined {
  return message.narration?.length ? undefined : message.commentary?.trim();
}

/** A local CLI turn's progress text, to-do list and notices, shown before its answer. */
export function CliTurnParts({ message, streaming = false }: { message: AgentMessage; streaming?: boolean }) {
  const commentary = commentaryOf(message);
  // A notice with a later call shows before that call; the rest show here.
  const notices = trailingNotices(message);
  if (!hasCliTurnParts(message)) return null;
  return (
    <div className="flex w-full min-w-0 flex-col gap-2">
      {commentary && (
        <p
          dir="auto"
          className="whitespace-pre-wrap text-[0.8125rem] leading-relaxed text-muted-foreground"
          data-testid="cli-commentary"
        >
          {commentary}
        </p>
      )}
      {message.todos && message.todos.steps.length > 0 && <TodoListCard todos={message.todos} live={streaming} />}
      {notices.map((n, i) => (
        <NoticeRow key={i} notice={n} recovered={noticeRecovered(n, message, streaming)} />
      ))}
    </div>
  );
}

const TODO_STATUS_KEYS = {
  pending: "agent.cli.todo_status.pending",
  in_progress: "agent.cli.todo_status.in_progress",
  stopped: "agent.cli.todo_status.stopped",
  completed: "agent.cli.todo_status.completed",
} as const;

/**
 * The to-do list (Claude's TodoWrite, a local CLI's plan), as Claude shows it:
 * a rail of steps, a knob on the running step with its `activeForm`, and the
 * leading completed steps folded behind "N earlier steps". The list is open
 * while work remains and closes to one line when every step is done.
 */
function TodoListCard({ todos, live }: { todos: TodoList; live: boolean }) {
  const [open, setOpen] = React.useState<boolean | null>(null);
  const [showEarlier, setShowEarlier] = React.useState(false);
  const steps = todos.steps;
  const total = steps.length;
  const allDone = todoAllDone(steps);
  const expanded = open ?? !allDone;
  const currentIndex = todoCurrentIndex(steps);
  const current = currentIndex >= 0 ? steps[currentIndex] : steps.find((s) => s.status === "pending");
  const counter = todoCounterStep(steps);
  const fold = todoFoldCount(steps);
  const rail = todoRailFill(steps);
  const summary = allDone ? msg("agent.cli.todos_all_done") : current ? todoTitle(current) : msg("agent.cli.todos");
  return (
    <section aria-label={msg("agent.cli.todos")} className="w-full min-w-0 rounded-lg border border-border/60 py-1.5">
      <button
        type="button"
        aria-expanded={expanded}
        aria-label={`${msg(expanded ? "agent.cli.todos_collapse" : "agent.cli.todos_expand")}, ${formatMsg("agent.cli.todos_progress", { done: counter, total })}`}
        onClick={() => setOpen(!expanded)}
        className="flex w-full min-w-0 cursor-pointer items-center gap-2 px-2.5 text-start text-xs text-muted-foreground"
      >
        {allDone ? (
          <CheckCircle className="size-3.5 shrink-0 text-[var(--status-success)]" aria-hidden="true" />
        ) : (
          <ListChecks className="size-3.5 shrink-0" aria-hidden="true" />
        )}
        <span dir="auto" className={cn("min-w-0 flex-1 truncate", expanded ? "font-medium text-foreground/80" : "text-foreground/90")}>
          {expanded ? msg("agent.cli.todos") : summary}
        </span>
        <span
          className={cn(
            "shrink-0 text-[0.6875rem] font-medium tabular-nums",
            allDone ? "text-[var(--status-success)]" : "text-muted-foreground",
          )}
        >
          {counter}/{total}
        </span>
        <CaretDown
          aria-hidden="true"
          className={cn(
            "size-3 shrink-0 transition-transform motion-reduce:transition-none",
            !expanded && "-rotate-90 rtl:rotate-90",
          )}
        />
      </button>
      {expanded && todos.explanation.trim() && (
        <p dir="auto" className="px-2.5 pt-1 text-xs text-muted-foreground">{todos.explanation}</p>
      )}
      {expanded && (
        <div className="max-h-72 overflow-y-auto px-2.5 pt-1 text-xs">
          {fold > 0 && (
            <button
              type="button"
              aria-expanded={showEarlier}
              onClick={() => setShowEarlier((v) => !v)}
              className="flex cursor-pointer items-center gap-1 py-1 ps-7 text-muted-foreground hover:text-foreground"
            >
              {showEarlier ? msg("agent.cli.todos_hide_earlier") : formatMsg("agent.cli.todos_earlier", { count: fold })}
              {showEarlier ? <CaretUp aria-hidden="true" className="size-3" /> : <CaretDown aria-hidden="true" className="size-3" />}
            </button>
          )}
          <ol className="flex flex-col">
            {steps.map((s, i) => {
              const folded = i < fold;
              const first = i === 0;
              const last = i === total - 1;
              const state = todoRowState(s, live);
              return (
                <li
                  key={i}
                  data-status={s.status}
                  className={cn(
                    "grid transition-[grid-template-rows,opacity] duration-200 ease-out motion-reduce:transition-none",
                    folded && !showEarlier ? "grid-rows-[0fr] opacity-0" : "grid-rows-[1fr] opacity-100",
                  )}
                  aria-hidden={folded && !showEarlier ? true : undefined}
                >
                  <div className="flex min-h-0 min-w-0 items-stretch gap-2 overflow-hidden">
                    <span aria-hidden="true" className="relative w-5 shrink-0">
                      {total > 1 && (
                        <span
                          className={cn(
                            "absolute left-1/2 w-0.5 -translate-x-1/2 bg-border",
                            first ? "top-3" : "top-0",
                            last ? "h-3" : "bottom-0",
                            first && last && "hidden",
                          )}
                        >
                          {rail[i] !== "none" && (
                            <span
                              className={cn(
                                "absolute inset-x-0 top-0 bg-[var(--status-running)]/70",
                                rail[i] === "whole" ? "bottom-0" : first ? "h-0" : "h-3",
                              )}
                            />
                          )}
                        </span>
                      )}
                      {s.status === "in_progress" && (
                        <span className="absolute left-1/2 top-3 size-[7px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-[var(--status-running)] motion-safe:animate-in motion-safe:zoom-in-50 forced-colors:bg-[CanvasText]" />
                      )}
                      {allDone && last && (
                        <CheckCircle className="absolute left-1/2 top-3 size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-background text-[var(--status-success)]" />
                      )}
                    </span>
                    <span
                      dir="auto"
                      className={cn(
                        "min-w-0 flex-1 py-1 wrap-anywhere transition-colors motion-reduce:transition-none motion-safe:animate-in motion-safe:fade-in",
                        s.status === "in_progress" ? "text-foreground" : "text-muted-foreground",
                      )}
                    >
                      {todoTitle(s)}
                      <span className="sr-only">, {msg(TODO_STATUS_KEYS[state])}</span>
                    </span>
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      )}
    </section>
  );
}

const NOTICE_ICON = { info: Info, warning: Warning, error: WarningCircle } as const;

/**
 * One retry, rate-limit or other notice of the CLI, inline in its turn. A retry
 * the turn got past reads "Provider recovered", as in T3 Code.
 */
export function NoticeRow({ notice, recovered = false }: { notice: ProviderNotice; recovered?: boolean }) {
  const Icon = recovered ? CheckCircle : NOTICE_ICON[notice.level];
  return (
    <div
      role={notice.level === "error" && !recovered ? "alert" : "status"}
      data-kind={notice.kind}
      data-recovered={recovered || undefined}
      className={cn(
        "flex min-w-0 items-start gap-2 text-[0.8125rem]",
        recovered
          ? "text-muted-foreground"
          : notice.level === "error"
            ? "text-destructive"
            : notice.level === "warning"
              ? "text-amber-700 dark:text-amber-300"
              : "text-muted-foreground",
      )}
    >
      <Icon className="mt-[0.2rem] size-3.5 shrink-0" aria-hidden="true" />
      <span className="min-w-0">
        {recovered && <span className="me-1.5 font-medium">{msg("agent.cli.notice_recovered")}</span>}
        <span dir="auto" className={cn(notice.level !== "info" && !recovered && "font-medium")}>
          {notice.kind === "code" ? msg("agent.code_run.unavailable") : notice.message}
        </span>
        {!recovered && notice.retryInS !== null && notice.retryInS > 0 && (
          <span className="ms-1.5 text-muted-foreground/80">
            {formatMsg("agent.cli.notice_retry", { seconds: Math.ceil(notice.retryInS) })}
          </span>
        )}
      </span>
    </div>
  );
}

/** T3 Code's goal titles; a status T3 does not name reads "Goal". */
const GOAL_TITLES = {
  active: "agent.cli.goal_active",
  paused: "agent.cli.goal_paused",
  blocked: "agent.cli.goal_blocked",
  usage_limited: "agent.cli.goal_usage_limited",
  budget_limited: "agent.cli.goal_budget_limited",
  complete: "agent.cli.goal_complete",
  completed: "agent.cli.goal_complete",
} as const;

/** The chat's Codex goal, as one line; `working` is true while a turn of the chat runs. */
export function GoalLine({ goal, working }: { goal: GoalUpdate; working: boolean }) {
  const complete = goal.status === "complete" || goal.status === "completed";
  // As T3 Code, an active goal with no turn running reads "Goal set".
  const title =
    goal.status === "active" && !working
      ? "agent.cli.goal_set"
      : (GOAL_TITLES[goal.status as keyof typeof GOAL_TITLES] ?? "agent.cli.goal");
  return (
    <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground" data-status={goal.status}>
      {complete ? (
        <CheckCircle className="size-3.5 shrink-0 text-[var(--status-success)]" aria-hidden="true" />
      ) : (
        <Target className="size-3.5 shrink-0" aria-hidden="true" />
      )}
      <span className="shrink-0 font-medium text-foreground/80">{msg(title)}</span>
      <span dir="auto" className="min-w-0 truncate" title={goal.objective}>
        {goal.objective}
      </span>
    </div>
  );
}

/** The action under a plan-mode turn's plan: the next turn carries it out. */
export function RunPlanButton({ onRun, disabled }: { onRun: () => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      onClick={onRun}
      disabled={disabled}
      className="inline-flex items-center gap-1.5 rounded-lg bg-ink-fill px-3 py-1.5 text-[0.8125rem] font-medium text-on-ink-fill transition-colors hover:bg-ink-fill-hover disabled:opacity-50 cursor-pointer disabled:cursor-default"
    >
      <Play className="size-3.5" aria-hidden="true" />
      {msg("agent.plan.run")}
    </button>
  );
}
