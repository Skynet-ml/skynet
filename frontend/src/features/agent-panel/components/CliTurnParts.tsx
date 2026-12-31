"use client";

import * as React from "react";
import { CaretRight, CheckCircle, Info, Play, Target, Warning, WarningCircle } from "@/shared/ui/icons";
import { engineMsg } from "@/features/local-engine/turns";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Reveal } from "@/shared/ui/agent/reveal";
import type { AgentMessage, ProviderNotice } from "@/shared/ui/agent/types";
import { UiActionsContext } from "@/shared/ui/agent/ui-block-view";
import { Button } from "@/shared/ui/primitives/button";

import { mcpSignInCommand } from "../lib/mcp-sign-in";
import { noticeRecovered, trailingNotices } from "../lib/notice-order";
import { diffLineKinds } from "../lib/tool-row-stats";
import type { FileChange, GoalUpdate } from "../lib/types";
import { AgentRequestCards } from "./AgentRequestCards";
import { McpSignInNotice } from "./McpSignInNotice";

// The parts of a local CLI's turn that T3 Code shows and the agent's own turns
// lack: progress text, notices, file diffs, the goal and plan mode. The to-do
// list shows only above the composer (TodoProgressPanel).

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

/**
 * Each changed file with its kind of change and its unified diff, as T3 Code's file-change item.
 * With `pathShown` the line above names the file, so a plain change shows its diff only.
 */
export function FileChangesList({
  changes,
  pathShown = false,
}: {
  changes: readonly FileChange[];
  pathShown?: boolean;
}) {
  return (
    <ul className="flex min-w-0 flex-col gap-2" data-testid="cli-file-changes">
      {changes.map((c, i) => (
        <li key={`${c.path}:${i}`} className="min-w-0">
          {!(pathShown && c.change === "modify") && (
            <div className="flex min-w-0 items-baseline gap-2 text-[0.75rem]">
              <span className="shrink-0 text-muted-foreground/80">
                {c.change in CHANGE_KEYS ? msg(CHANGE_KEYS[c.change as keyof typeof CHANGE_KEYS]) : null}
              </span>
              {!pathShown && (
                <bdi dir="ltr" className="min-w-0 truncate font-mono text-foreground/90" title={c.path}>
                  {c.oldPath ? `${c.oldPath} → ${c.path}` : c.path}
                </bdi>
              )}
            </div>
          )}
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
  return Boolean(commentaryOf(message) || trailingNotices(message).length || message.requests?.length);
}

/**
 * The turn's progress text as one block, for a turn saved before narration.
 * With narration, each part heads its own steps in the history instead.
 */
function commentaryOf(message: AgentMessage): string | undefined {
  return message.narration?.length ? undefined : message.commentary?.trim();
}

/** A local CLI turn's progress text and notices, shown before its answer. */
export function CliTurnParts({
  message,
  streaming = false,
}: {
  message: AgentMessage;
  streaming?: boolean;
}) {
  const commentary = commentaryOf(message);
  // A notice with a later call shows before that call; the rest show here.
  const trailing = trailingNotices(message);
  // Several start-up warnings of one CLI (old settings, MCP servers that failed) fold into one row.
  const foldable = trailing.filter(isPlainWarning);
  const folded = foldable.length > 1 ? foldable : [];
  const notices = folded.length ? trailing.filter((n) => !isPlainWarning(n)) : trailing;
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
      {folded.length > 0 && <WarningsRow notices={folded} />}
      {notices.map((n, i) => (
        <NoticeRow key={i} notice={n} recovered={noticeRecovered(n, message, streaming)} />
      ))}
      {message.requests && <AgentRequestCards requests={message.requests} />}
    </div>
  );
}

/** A warning that only informs: no retry, nothing to act on in the chat. */
function isPlainWarning(notice: ProviderNotice): boolean {
  return (
    notice.level === "warning" &&
    (notice.kind === "other" || notice.kind === "deprecation") &&
    !notice.mcpSignIn &&
    !mcpSignInCommand(notice.message)
  );
}

/** Several plain warnings as one closed row; a click shows each one. */
function WarningsRow({ notices }: { notices: readonly ProviderNotice[] }) {
  const [open, setOpen] = React.useState(false);
  return (
    <div className="min-w-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex max-w-full cursor-pointer items-center gap-2 rounded-sm text-[0.8125rem] font-medium text-amber-700 outline-none focus-visible:ring-2 focus-visible:ring-ring dark:text-amber-300"
      >
        <Warning className="size-3.5 shrink-0" aria-hidden="true" />
        <span>{formatMsg("agent.cli.notice_warnings", { count: notices.length })}</span>
        <CaretRight
          className={cn(
            "size-3 shrink-0 transition-transform duration-150",
            open ? "rotate-90" : "rtl:-scale-x-100",
          )}
          aria-hidden="true"
        />
      </button>
      <Reveal open={open}>
        <div className="flex min-w-0 flex-col gap-2 pt-2">
          {notices.map((n, i) => (
            <NoticeRow key={i} notice={n} />
          ))}
        </div>
      </Reveal>
    </div>
  );
}

const NOTICE_ICON = { info: Info, warning: Warning, error: WarningCircle } as const;

/**
 * One retry, rate-limit or other notice of the CLI, inline in its turn. A retry
 * the turn got past reads "Provider recovered", as in T3 Code.
 */
export function NoticeRow({ notice, recovered = false }: { notice: ProviderNotice; recovered?: boolean }) {
  const Icon = recovered ? CheckCircle : NOTICE_ICON[notice.level];
  const runCommand = React.useContext(UiActionsContext)?.runCommand;
  const signIn = mcpSignInCommand(notice.message);
  if (notice.mcpSignIn) return <McpSignInNotice target={notice.mcpSignIn} at={notice.at ?? 0} />;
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
      <span className="min-w-0 [overflow-wrap:anywhere]">
        {recovered && <span className="me-1.5 font-medium">{msg("agent.cli.notice_recovered")}</span>}
        <span dir="auto" className={cn(notice.level !== "info" && !recovered && "font-medium")}>
          {notice.kind === "code"
            ? msg("agent.code_run.unavailable")
            : notice.kind === "handoff"
              ? engineMsg("local_engine.turn.handoff")
              : notice.message}
        </span>
        {!recovered && notice.retryInS !== null && notice.retryInS > 0 && (
          <span className="ms-1.5 text-muted-foreground/80">
            {formatMsg("agent.cli.notice_retry", { seconds: Math.ceil(notice.retryInS) })}
          </span>
        )}
      </span>
      {signIn && runCommand && (
        <Button size="xs" variant="outline" onClick={() => runCommand(signIn)}>
          {msg("agent.cli.mcp_sign_in")}
        </Button>
      )}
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
