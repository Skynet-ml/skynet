"use client";

import * as React from "react";
import { CaretDown, Check, CheckCircle, Info, ListChecks, Play, Target, Warning, WarningCircle } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import type { AgentMessage, ProviderNotice, TodoList } from "@/shared/ui/agent/types";

import { noticeRecovered, trailingNotices } from "../lib/notice-order";
import { diffLineKinds } from "../lib/tool-row-stats";
import type { FileChange, GoalUpdate } from "../lib/types";

// The parts of a local CLI's turn that T3 Code shows and the agent's own turns
// lack: progress text, the to-do list, notices, file diffs, prompt chips, the
// goal, plan mode and the CLI's own questions.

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
  return Boolean(message.commentary?.trim() || message.todos?.steps.length || trailingNotices(message).length);
}

/** A local CLI turn's progress text, to-do list and notices, shown before its answer. */
export function CliTurnParts({ message, streaming = false }: { message: AgentMessage; streaming?: boolean }) {
  const commentary = message.commentary?.trim();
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
      {message.todos && message.todos.steps.length > 0 && <TodoListCard todos={message.todos} />}
      {notices.map((n, i) => (
        <NoticeRow key={i} notice={n} recovered={noticeRecovered(n, message, streaming)} />
      ))}
    </div>
  );
}

const TODO_STATUS_KEYS = {
  pending: "agent.cli.todo_status.pending",
  in_progress: "agent.cli.todo_status.in_progress",
  completed: "agent.cli.todo_status.completed",
} as const;

/**
 * The CLI's to-do list, as T3 Code's task list: a "done/total" count, and only
 * the current step (or "All done") until the user expands it.
 */
function TodoListCard({ todos }: { todos: TodoList }) {
  const [expanded, setExpanded] = React.useState(false);
  const total = todos.steps.length;
  const done = todos.steps.filter((s) => s.status === "completed").length;
  const current =
    todos.steps.find((s) => s.status === "in_progress") ?? todos.steps.find((s) => s.status === "pending");
  const shown = expanded ? todos.steps : current ? [current] : [];
  return (
    <section
      aria-label={msg("agent.cli.todos")}
      className="w-full min-w-0 rounded-lg border border-border/60 py-1.5"
    >
      <div className="flex items-center gap-2 px-2.5 text-xs text-muted-foreground">
        <ListChecks className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="font-medium text-foreground/80">{msg("agent.cli.todos")}</span>
        <button
          type="button"
          aria-expanded={expanded}
          aria-label={`${msg(expanded ? "agent.cli.todos_collapse" : "agent.cli.todos_expand")}, ${formatMsg("agent.cli.todos_progress", { done, total })}`}
          onClick={() => setExpanded((v) => !v)}
          className="ms-auto flex cursor-pointer items-center gap-1 rounded px-1 hover:bg-muted/50"
        >
          <span
            className={cn(
              "text-[0.6875rem] font-medium tabular-nums",
              done === total ? "text-[var(--success)]" : "text-muted-foreground",
            )}
          >
            {done}/{total}
          </span>
          <CaretDown
            aria-hidden="true"
            className={cn("size-3 shrink-0 transition-transform", !expanded && "-rotate-90 rtl:rotate-90")}
          />
        </button>
      </div>
      {expanded && todos.explanation.trim() && (
        <p dir="auto" className="px-2.5 pt-1 text-xs text-muted-foreground">{todos.explanation}</p>
      )}
      <ol className="flex max-h-48 flex-col overflow-y-auto text-xs">
        {!expanded && !current && <li className="px-2.5 py-1 text-muted-foreground/60">{msg("agent.cli.todos_all_done")}</li>}
        {shown.map((s) => (
          <li
            key={todos.steps.indexOf(s)}
            className="flex min-w-0 items-start gap-2 px-2.5 py-1"
            data-status={s.status}
          >
            <span
              aria-hidden="true"
              className={cn(
                "flex h-4 shrink-0 items-center",
                s.status === "completed"
                  ? "text-[var(--success)]"
                  : s.status === "in_progress"
                    ? "text-primary"
                    : "text-muted-foreground/40",
              )}
            >
              {s.status === "completed" ? (
                <Check className="size-3.5" />
              ) : (
                <span className="flex size-3.5 items-center justify-center rounded-full border-[1.5px] border-current">
                  {s.status === "in_progress" && <span className="size-1.5 rounded-full bg-current" />}
                </span>
              )}
            </span>
            <span
              dir="auto"
              className={cn(
                "min-w-0 flex-1 wrap-anywhere",
                s.status === "completed"
                  ? "text-muted-foreground/60"
                  : s.status === "in_progress"
                    ? "text-foreground/90"
                    : "text-muted-foreground",
              )}
            >
              <span className="sr-only">{msg(TODO_STATUS_KEYS[s.status])}: </span>
              {s.step}
            </span>
          </li>
        ))}
      </ol>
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
          {notice.message}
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
        <CheckCircle className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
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

/** The composer's plan-mode switch, for a local CLI that has a plan mode. */
export function PlanModeToggle({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      aria-label={msg("agent.plan_mode.label")}
      title={msg(on ? "agent.plan_mode.on" : "agent.plan_mode.off")}
      onClick={() => onChange(!on)}
      className={cn(
        "inline-flex size-9 shrink-0 items-center justify-center rounded-lg",
        "min-h-[44px] transition-all duration-150 hover:bg-accent/60 active:scale-[0.97] cursor-pointer md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
        on ? "bg-primary/10 text-primary" : "text-muted-foreground",
      )}
    >
      <ListChecks className="size-4" aria-hidden="true" />
    </button>
  );
}

/** The action under a plan-mode turn's plan: the next turn carries it out. */
export function RunPlanButton({ onRun, disabled }: { onRun: () => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      onClick={onRun}
      disabled={disabled}
      className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-[0.8125rem] font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-50 cursor-pointer disabled:cursor-default"
    >
      <Play className="size-3.5" aria-hidden="true" />
      {msg("agent.plan.run")}
    </button>
  );
}
