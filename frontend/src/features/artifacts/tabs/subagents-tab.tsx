"use client";

import * as React from "react";

import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  BACKGROUND_STATES,
  BackgroundStateLabel,
  FactDot,
} from "@/shared/ui/agent/background-state";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import {
  hasSubagentModel,
  SubagentDefaultsContext,
  SubagentModelChip,
  subagentModel,
  type SubagentFallback,
} from "@/shared/ui/agent/subagent-model";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import {
  backgroundOf,
  subagentEnd,
  transcriptOf,
  waitsForMemory,
  type SubagentItem,
} from "@/shared/lib/subagent-transcript";
import type { ToolNameLookup } from "@/shared/ui/agent/tool-names";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import { cancelJob } from "@/shared/lib/api";
import { parseSourceKey, type ApiSource } from "@/shared/lib/api-route";
import {
  AgentRobot,
  ArrowLeft,
  ChartLineUp,
  Square,
  Stack,
  TerminalWindow,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";

import { isActiveRun } from "../hooks/use-artifact-jobs";
import { ListDetail } from "../components/ListDetail";
import { refreshHostedChatRuns, useHostedChatRuns } from "../hooks/use-hosted-chat-runs";
import type { ChatRun } from "../lib/api";
import {
  elapsedMs,
  runState,
  runningCount,
  type BackgroundKind,
  type BackgroundShell,
  type BackgroundState,
} from "../lib/background-tasks";
import { EmptyState, TabLoadError, TabLoading, useTabWait } from "./empty-state";
import { openPaneTab, type TabContext, type TabProps, type TabView } from "./registry";
import { TooltipButton } from "@/shared/ui/tooltip-button";

// The chat panel lists its background shell commands with this, and publishes them here.
export {
  listBackgroundShells,
  stableShellLister,
  worksInBackground,
} from "../lib/background-tasks";

/** One subagent call of the chat, with its own calls. */
export type SubagentEntry = SubagentItem;

/**
 * What the chat panel gives the Subagents tab (SKY-1341). The chat and the
 * pane are apart in the page, so the chat publishes this and the tab reads it.
 */
export interface SubagentsSource {
  /** The chat's subagent calls, newest first. */
  items: readonly SubagentEntry[];
  /** The main chat's tool rows, so a subagent's chat shows its calls the same way. */
  renderToolCall?: (call: AgentToolCall, ctx: { isRetry: boolean }) => React.ReactNode;
  isStepCall?: (call: AgentToolCall) => boolean;
  toolNames?: ToolNameLookup;
  stepKind?: (call: AgentToolCall) => ActivityKind;
  stepLabel?: (call: AgentToolCall) => string | null;
  /** The chat's elapsed-time format, so a subagent's time reads as its tool row's. */
  formatElapsed: (ms: number) => string;
  /** Whether the chat can stop this running subagent. */
  canStop: (call: AgentToolCall) => boolean;
  stop: (callId: string) => void;
  stopAll: () => void;
  /** Whether a running subagent waits for the user's approval or answer. */
  isWaiting?: (call: AgentToolCall) => boolean;
  /** The model each subagent call ran at when the call names none. */
  defaults?: SubagentFallback;
  /** The chat's shell commands that run in the background, newest first. */
  shells?: readonly BackgroundShell[];
  /** A shell command's full text and last output, in the chat's own command box. */
  renderShell?: (shell: BackgroundShell) => React.ReactNode;
}

let current: SubagentsSource | null = null;
const listeners = new Set<() => void>();

/**
 * Give the chat's subagents to the tab, or take them away.
 *
 * Args:
 *   source: The chat's subagents; null when the chat leaves the screen.
 */
export function publishSubagents(source: SubagentsSource | null): void {
  if (current === source) return;
  current = source;
  for (const listener of listeners) listener();
}

/**
 * Take the chat's subagents away only when they are still the ones on show.
 *
 * Args:
 *   source: The subagents that a chat published.
 */
export function unpublishSubagents(source: SubagentsSource): void {
  if (current === source) publishSubagents(null);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The subagents of the chat on screen, or null. */
export function useSubagents(): SubagentsSource | null {
  return React.useSyncExternalStore(
    subscribe,
    () => current,
    () => null,
  );
}

export type SubagentStatus = BackgroundState;

/** What a subagent's row and header show. */
export interface SubagentInfo {
  name: string;
  task: string;
  /** The model id the call names, for its logo and name; null when it names none. */
  modelId: string | null;
  /** The reasoning effort the call names, or null. */
  effort: string | null;
  status: SubagentStatus;
  /** Elapsed time while it runs, total time when it ended; null with no start time. */
  elapsedMs: number | null;
  /** The subagent's newest call while it runs. */
  activity: string | null;
  /** The first line of its report once it ended. */
  report: string | null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function firstLine(text: string): string {
  return (
    text
      .split("\n")
      .find((line) => line.trim())
      ?.trim() ?? ""
  );
}

// A task's first line names the row; a longer line ends with an ellipsis.
const NAME_CHARS = 60;

/**
 * Read what a subagent's row and header show.
 *
 * Args:
 *   entry: The subagent call and its own calls.
 *   now: The time, in epoch ms, for a running subagent's elapsed time.
 *
 * Returns:
 *   The row's fields. A CLI names the task `task`, `prompt` or `description`.
 */
export function subagentInfo(entry: SubagentEntry, now: number): SubagentInfo {
  const { call, children } = entry;
  const payload = call.payload ?? {};
  const args = (payload.arguments ?? {}) as Record<string, unknown>;
  const task =
    str(args.task) ?? str(args.prompt) ?? str(args.description) ?? str(call.reason) ?? "";
  const line = str(args.description) ?? firstLine(task);
  const name =
    (line.length > NAME_CHARS ? `${line.slice(0, NAME_CHARS - 1).trimEnd()}…` : line) ||
    msg("agent.subagents.unnamed");
  const { modelId, effort } = subagentModel(args);
  const { status, endedAt } = subagentEnd(call);
  const end = status === "running" ? Math.max(now, call.startedAt) : endedAt;
  const last = children.at(-1);
  // A stopped or lost subagent's result is the backend's English report of that; the status label says it.
  // A background subagent's result is the CLI's launch text, not a report.
  const result =
    status !== "stopped" &&
    status !== "lost" &&
    payload.background !== true &&
    typeof payload.result === "string"
      ? firstLine(payload.result)
      : "";
  return {
    name,
    task,
    modelId,
    effort,
    status,
    elapsedMs: call.startedAt && end ? end - call.startedAt : null,
    activity: waitsForMemory(call)
      ? msg("agent.subagent.waiting_memory")
      : status === "running" && last
        ? (str(last.reason) ?? last.tool)
        : null,
    report: status !== "running" && result ? result : null,
  };
}

/**
 * Build a subagent's own chat for the main chat's renderer: its task as the
 * first message, then its thinking, calls and text in the order they ran, and
 * its report as the last message.
 *
 * Args:
 *   entry: The subagent call and its own calls.
 *
 * Returns:
 *   The messages. Each stretch of text ends one agent message; a hidden user
 *   message carries the next one on in the same turn.
 */
export function subagentMessages(entry: SubagentEntry): AgentMessage[] {
  const { call, children } = entry;
  const { status } = subagentEnd(call);
  const running = status === "running";
  const messages: AgentMessage[] = [{ role: "user", content: subagentInfo(entry, 0).task }];
  let cur: AgentMessage = { role: "assistant", content: "", toolCalls: [], thinkingSegments: [] };
  let placed = 0;
  let base = 0;
  const open = () => {
    if (!cur.content) return;
    messages.push(cur, { role: "user", content: "", hidden: true });
    cur = { role: "assistant", content: "", toolCalls: [], thinkingSegments: [] };
    base = placed;
  };
  const place = (upTo: number) => {
    if (placed >= Math.min(upTo, children.length)) return;
    open();
    while (placed < Math.min(upTo, children.length)) cur.toolCalls!.push(children[placed++]!);
  };
  const entries = transcriptOf(call.payload);
  entries.forEach((e, i) => {
    place(e.tools);
    if (e.kind === "thinking") {
      open();
      const live = running && i === entries.length - 1;
      cur.thinkingSegments = [
        ...(cur.thinkingSegments ?? []),
        {
          reasoning: e.text,
          startedAt: e.at,
          endedAt: live ? null : e.end,
          toolsBefore: placed - base,
        },
      ];
    } else cur.content += e.text;
  });
  place(children.length);
  const result =
    status !== "stopped" &&
    status !== "lost" &&
    call.payload?.background !== true &&
    typeof call.payload?.result === "string"
      ? call.payload.result.trim()
      : "";
  if (!running && result && cur.content.trim() !== result) {
    open();
    cur.content = result;
  }
  messages.push(cur);
  return messages;
}

/** The helper that a call runs: a follow-up names the helper of its first call. */
function helperOf({ call }: SubagentEntry): string {
  return str((call.payload?.arguments as Record<string, unknown> | undefined)?.helper) ?? call.id;
}

/**
 * Keep one entry for each helper: its newest task. An older task that still runs keeps its own
 * row, so its Stop stays in reach.
 *
 * Args:
 *   items: The chat's subagent calls, newest first.
 *
 * Returns:
 *   The entries to list, newest first.
 */
function onePerHelper(items: readonly SubagentEntry[]): SubagentEntry[] {
  const listed = new Set<string>();
  return items.filter((entry) => {
    const helper = helperOf(entry);
    if (listed.has(helper) && subagentEnd(entry.call).status !== "running") return false;
    listed.add(helper);
    return true;
  });
}

/** The time now, ticking each second while `running`. */
function useNow(running: boolean): number {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [running]);
  return now;
}

const WAITING_LABEL: MessageKey = "sidebar.chats.status_waiting";

/** The words for a state; a subagent that waits for the user says so, as a chat row does. */
function StateLabel({
  state,
  waiting,
  reason,
}: {
  state: BackgroundState;
  waiting?: boolean;
  reason: string | null;
}) {
  if (waiting) return <span data-state-label={state}>{msg(WAITING_LABEL)}</span>;
  return <BackgroundStateLabel state={state} reason={reason} />;
}

// The same status colors as optimization and chat rows: a running subagent shows the
// working arc, an ended one a plain dot in its status color.
function StatusDot({ status, waiting }: { status: SubagentStatus; waiting?: boolean }) {
  return (
    <span data-status={status} data-waiting={waiting || undefined} className="inline-flex shrink-0">
      <SidebarRowStatusMark
        status={waiting ? "question" : status === "running" ? "working" : null}
        label={msg(waiting ? WAITING_LABEL : BACKGROUND_STATES[status].label)}
        color={status === "running" ? undefined : BACKGROUND_STATES[status].color}
      />
    </span>
  );
}

// The same look as the stop button of the terminal sign-in (CliTerminal's ACTION_CLASS).
const STOP_CLASS =
  "size-6 text-muted-foreground duration-150 ease-out hover:bg-accent hover:text-foreground focus-visible:border-transparent focus-visible:text-primary focus-visible:ring-0 active:scale-90 active:duration-75 [&_svg]:transition-transform [&_svg]:duration-200 [&_svg]:ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:[&_svg]:transition-none";

function StopButton({ name, onStop }: { name: string; onStop: () => void }) {
  return (
    <TooltipButton tooltip={msg("agent.subagents.stop")}>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        onClick={onStop}
        aria-label={formatMsg("agent.background.stop_named", { title: name })}
        className={STOP_CLASS}
      >
        <Square className="size-3.5" aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

const KIND_ICON: Record<BackgroundKind, typeof AgentRobot> = {
  shell: TerminalWindow,
  optimization: ChartLineUp,
  subagent: AgentRobot,
};

const KIND_LABEL: Record<BackgroundKind, MessageKey> = {
  shell: "agent.background.kind.shell",
  optimization: "agent.background.kind.optimization",
  subagent: "agent.background.kind.subagent",
};

function KindIcon({ kind }: { kind: BackgroundKind }) {
  const Icon = KIND_ICON[kind];
  return (
    <span
      data-kind={kind}
      role="img"
      aria-label={msg(KIND_LABEL[kind])}
      className="inline-flex shrink-0 text-muted-foreground"
    >
      <Icon className="size-3.5" aria-hidden="true" />
    </span>
  );
}

/** A row's state label and time, after its name. */
function RowFacts({
  state,
  waiting,
  elapsed,
  format,
  reason = null,
}: {
  state: BackgroundState;
  waiting?: boolean;
  elapsed: number | null;
  format: (ms: number) => string;
  reason?: string | null;
}) {
  return (
    <span className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
      <StateLabel state={state} waiting={waiting} reason={reason} />
      {elapsed !== null && (
        <>
          <FactDot />
          <span data-elapsed className="tabular-nums">
            {format(elapsed)}
          </span>
        </>
      )}
    </span>
  );
}

function SubagentRow({
  entry,
  now,
  source,
  onOpen,
}: {
  entry: SubagentEntry;
  now: number;
  source: SubagentsSource;
  onOpen: () => void;
}) {
  const info = subagentInfo(entry, now);
  const detail = info.status === "running" ? info.activity : info.report;
  const waiting = info.status === "running" && source.isWaiting?.(entry.call);
  return (
    <li
      data-subagent={entry.call.id}
      className="flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-accent/50"
    >
      <button
        type="button"
        data-opens={entry.call.id}
        onClick={onOpen}
        aria-label={formatMsg("agent.subagents.open_named", { title: info.name })}
        className={cn(
          FOCUS_RING,
          "flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 rounded-sm text-start",
        )}
      >
        <span className="flex min-w-0 items-center gap-2 text-sm">
          <StatusDot status={info.status} waiting={waiting} />
          <KindIcon kind="subagent" />
          {/* As wide as its text, so a name in the other direction stays beside the icon. */}
          <span className="flex min-w-0 flex-1">
            <span data-name dir="auto" className="min-w-0 truncate font-medium">
              {info.name}
            </span>
          </span>
          <RowFacts
            state={info.status}
            waiting={waiting}
            elapsed={info.elapsedMs}
            format={source.formatElapsed}
            reason={backgroundOf(entry.call).reason}
          />
        </span>
        {detail && (
          <span data-detail className="truncate ps-3.5 text-xs text-muted-foreground">
            {detail}
          </span>
        )}
        {hasSubagentModel(info, source.defaults?.(entry.call.id)) && (
          <span className="flex min-w-0 items-center ps-3.5 text-[0.6875rem] text-muted-foreground">
            <SubagentModelChip model={info} fallback={source.defaults?.(entry.call.id)} />
          </span>
        )}
      </button>
      {info.status === "running" && source.canStop(entry.call) && (
        <StopButton name={info.name} onStop={() => source.stop(entry.call.id)} />
      )}
    </li>
  );
}

/** A shell command's or an optimization's row. Only a row with `onStop` shows Stop; `children` open under it. */
function TaskRow({
  id,
  kind,
  name,
  state,
  elapsed,
  format,
  reason,
  onStop,
  children,
}: {
  id: string;
  kind: Exclude<BackgroundKind, "subagent">;
  name: string;
  state: BackgroundState;
  elapsed: number | null;
  format: (ms: number) => string;
  reason?: string | null;
  onStop?: () => void;
  children?: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);
  // As wide as its text, so a name in the other direction stays beside the icon.
  const label = (
    <span dir="auto" className="min-w-0 truncate">
      {name}
    </span>
  );
  const nameClass = "flex min-w-0 flex-1 font-medium";
  return (
    <li
      data-task={id}
      className="flex flex-wrap items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-accent/50"
    >
      <StatusDot status={state} />
      <KindIcon kind={kind} />
      {children ? (
        <button
          type="button"
          data-name
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className={cn(FOCUS_RING, nameClass, "cursor-pointer rounded-sm text-start")}
        >
          {label}
        </button>
      ) : (
        <span data-name className={nameClass}>
          {label}
        </span>
      )}
      <RowFacts state={state} elapsed={elapsed} format={format} reason={reason} />
      {state === "running" && onStop && <StopButton name={name} onStop={onStop} />}
      {open && children && (
        <div data-command className="min-w-0 basis-full">
          {children}
        </div>
      )}
    </li>
  );
}

/** Show the empty Background tasks tab as the Tasks, Data and Artifacts tabs show theirs. */
function BackgroundEmpty() {
  return (
    <EmptyState
      icon={Stack}
      text={formatMsg("artifacts.tab_empty", { tab: msg("agent.background.tab") })}
    />
  );
}

// The chat's elapsed-time format, for a pane with no chat on show.
function formatElapsedFallback(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(seconds / 60);
  if (minutes === 0) return formatMsg("agent.elapsed.seconds", { seconds });
  const hours = Math.floor(minutes / 60);
  if (hours === 0)
    return formatMsg("agent.elapsed.minutes", {
      minutes,
      seconds: String(seconds % 60).padStart(2, "0"),
    });
  return formatMsg("agent.elapsed.hours", {
    hours,
    minutes: String(minutes % 60).padStart(2, "0"),
  });
}

/** One row of the tab, of any kind. `at` orders rows of a group, newest first. */
type BackgroundRow =
  | { kind: "subagent"; id: string; state: BackgroundState; at: number; entry: SubagentEntry }
  | { kind: "shell"; id: string; state: BackgroundState; at: number; shell: BackgroundShell }
  | { kind: "optimization"; id: string; state: BackgroundState; at: number; run: ChatRun };

function backgroundRows(
  source: Pick<SubagentsSource, "items" | "shells"> | null,
  runs: readonly ChatRun[],
): BackgroundRow[] {
  const rows: BackgroundRow[] = [
    ...onePerHelper(source?.items ?? []).map((entry) => ({
      kind: "subagent" as const,
      id: entry.call.id,
      state: subagentInfo(entry, 0).status,
      at: entry.call.startedAt,
      entry,
    })),
    ...(source?.shells ?? []).map((shell) => ({
      kind: "shell" as const,
      id: shell.id,
      state: shell.state,
      at: shell.startedAt,
      shell,
    })),
    ...runs.map((run) => ({
      kind: "optimization" as const,
      id: run.id,
      state: runState(run.status, isActiveRun(run)),
      at: Date.parse(run.created_at) || 0,
      run,
    })),
  ];
  return rows.sort((a, b) => b.at - a.at);
}

/** The chat's runs: the pane's list for a local chat, the hosted proxy's for a hosted one. */
function useChatRuns(ctx: Pick<TabContext, "chatKey" | "background">): {
  runs: readonly ChatRun[];
  /** A read succeeded, so an empty list means the chat has no runs. */
  loaded: boolean;
  /** The last read failed. */
  error: boolean;
  source: ApiSource;
} {
  const hosted = ctx.chatKey ? parseSourceKey(ctx.chatKey).source === "hosted" : false;
  const hostedRuns = useHostedChatRuns(hosted ? ctx.chatKey : null);
  if (hosted) return { ...hostedRuns, source: "hosted" };
  const { runs = [], loaded = true, error = false } = ctx.background ?? {};
  return { runs, loaded, error, source: "local" };
}

/** The subagents and commands that `turn` started and that run now, without optimization runs. */
export function runningTasks(
  source: Pick<SubagentsSource, "items" | "shells">,
  turn: readonly AgentMessage[],
): number {
  const started = new Set(turn.flatMap((m) => (m.toolCalls ?? []).map((c) => c.id)));
  return runningCount(backgroundRows(source, []).filter((row) => started.has(row.id)));
}

/**
 * Count the chat's background tasks that still run: subagents, shell commands and optimizations.
 *
 * Args:
 *   ctx: The pane's chat key and its local lists.
 *
 * Returns:
 *   The number of running tasks.
 */
export function useBackgroundRunning(ctx: Pick<TabContext, "chatKey" | "background">): number {
  const source = useSubagents();
  const { runs } = useChatRuns(ctx);
  return runningCount(backgroundRows(source, runs));
}

// Remembers how many rows the tab last listed, for its next skeleton.
const BACKGROUND_LAYOUT_KEY = "artifacts-tab:background";

function BackgroundList({
  source,
  ctx,
  onOpen,
}: {
  source: SubagentsSource | null;
  ctx: TabContext;
  onOpen: (id: string) => void;
}) {
  const { runs, loaded, error, source: apiSource } = useChatRuns(ctx);
  const rows = backgroundRows(source, runs);
  const active = rows.filter((r) => r.state === "running");
  const ended = rows.filter((r) => r.state !== "running");
  const now = useNow(active.length > 0);
  const skeletonRows = useSkeletonRows(BACKGROUND_LAYOUT_KEY, 32, 3);
  useRememberedCount(BACKGROUND_LAYOUT_KEY, loaded ? rows.length : null);
  const refresh = () => {
    if (apiSource === "hosted") refreshHostedChatRuns(ctx.chatKey);
    else ctx.background?.refresh();
  };
  const wait = useTabWait(
    "artifacts-background",
    !rows.length && !loaded && !error,
    error,
    ctx.chatKey,
  );
  // An empty list before a good read of the runs is unknown, not empty.
  if (!rows.length && !loaded)
    return error ? (
      <TabLoadError text={msg("artifacts.jobs_tab.load_failed")} onRetry={refresh} />
    ) : (
      <TabLoading
        rows={skeletonRows}
        variant="background"
        empty={formatMsg("artifacts.tab_empty", { tab: msg("agent.background.tab") })}
        wait={wait}
      />
    );
  if (!rows.length) return <BackgroundEmpty />;
  const format = source?.formatElapsed ?? formatElapsedFallback;
  // A failed cancel leaves the run active; the next read shows it still runs.
  const cancel = (id: string) => cancelJob(id, apiSource).then(refresh, refresh);
  const canStop = (row: BackgroundRow) =>
    row.state === "running" &&
    (row.kind === "optimization" ||
      (source !== null &&
        (row.kind === "shell" ? row.shell.canStop : source.canStop(row.entry.call))));
  // Stop all also reaches the rows with no Stop of their own: it ends the reply that runs them.
  const stopAll = () => {
    if (active.some((r) => r.kind !== "optimization")) source?.stopAll();
    for (const row of active) if (row.kind === "optimization") void cancel(row.id);
  };
  const render = (row: BackgroundRow) => {
    if (row.kind === "subagent")
      return (
        source && (
          <SubagentRow
            key={row.id}
            entry={row.entry}
            now={now}
            source={source}
            onOpen={() => onOpen(row.id)}
          />
        )
      );
    if (row.kind === "shell")
      return (
        <TaskRow
          key={row.id}
          id={row.id}
          kind="shell"
          name={row.shell.name || msg("agent.background.unnamed_shell")}
          state={row.state}
          elapsed={elapsedMs(row.shell.startedAt, row.shell.endedAt, row.state === "running", now)}
          format={format}
          reason={row.shell.reason}
          onStop={canStop(row) ? () => source?.stop(row.id) : undefined}
        >
          {source?.renderShell?.(row.shell)}
        </TaskRow>
      );
    return (
      <TaskRow
        key={row.id}
        id={row.id}
        kind="optimization"
        name={row.run.name}
        state={row.state}
        // A run has no end time, so only a running one shows its time.
        elapsed={row.state === "running" ? elapsedMs(row.at, null, true, now) : null}
        format={format}
        onStop={() => void cancel(row.id)}
      />
    );
  };
  const section = (key: string, entries: readonly BackgroundRow[], heading?: React.ReactNode) =>
    entries.length > 0 && (
      <section data-section={key} className="flex flex-col gap-1">
        {heading}
        <ul className="flex flex-col">{entries.map(render)}</ul>
      </section>
    );
  return (
    <div data-list-scroll className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-3">
      {section(
        "active",
        active,
        <h3 className="flex items-center justify-between gap-2 px-2 text-xs! font-medium! text-muted-foreground">
          {formatMsg("agent.background.running_count", { count: active.length })}
          {active.length > 0 && (
            <TooltipButton tooltip={msg("agent.background.stop_all")}>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                data-stop-all
                onClick={stopAll}
                aria-label={msg("agent.background.stop_all")}
                className={STOP_CLASS}
              >
                <Square className="size-3.5" aria-hidden="true" />
              </Button>
            </TooltipButton>
          )}
        </h3>,
      )}
      {/* Ended tasks follow the running ones with no heading of their own. */}
      {section("done", ended)}
    </div>
  );
}

function SubagentDetail({
  entry,
  earlier,
  source,
  onBack,
}: {
  entry: SubagentEntry;
  /** The same helper's earlier tasks, oldest first. */
  earlier: readonly SubagentEntry[];
  source: SubagentsSource;
  onBack: () => void;
}) {
  const running = subagentEnd(entry.call).status === "running";
  const now = useNow(running);
  const info = subagentInfo(entry, now);
  const waiting = running && source.isWaiting?.(entry.call);
  const messages = React.useMemo(
    () => [...earlier, entry].flatMap(subagentMessages),
    [earlier, entry],
  );
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-start gap-2 border-b border-border/40 px-3 py-2">
        <TooltipButton tooltip={msg("agent.subagents.back")}>
          <button
            type="button"
            data-back
            onClick={onBack}
            aria-label={msg("agent.subagents.back")}
            className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 mt-0.5 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-soft focus-visible:ring-2 focus-visible:ring-ring transition-colors duration-150 ease-out hover:bg-accent motion-reduce:transition-none"
          >
            <ArrowLeft
              className="size-3.5 rtl:-scale-x-100 group-hover/btn:-translate-x-0.5 rtl:group-hover/btn:translate-x-0.5"
              aria-hidden="true"
            />
          </button>
        </TooltipButton>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span data-name dir="auto" className="max-w-full self-start truncate text-sm font-medium">
            {info.name}
          </span>
          <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-muted-foreground">
            <span
              data-status-label={info.status}
              className="inline-flex shrink-0 items-center gap-1.5"
            >
              {/* The label reads the state out; the dot's own name would say it twice. */}
              <span aria-hidden="true" className="inline-flex">
                <StatusDot status={info.status} waiting={waiting} />
              </span>
              <StateLabel
                state={info.status}
                waiting={waiting}
                reason={backgroundOf(entry.call).reason}
              />
            </span>
            {info.elapsedMs !== null && (
              <>
                <FactDot />
                <span className="shrink-0 tabular-nums">
                  {source.formatElapsed(info.elapsedMs)}
                </span>
              </>
            )}
            {hasSubagentModel(info, source.defaults?.(entry.call.id)) && (
              <>
                <FactDot />
                <SubagentModelChip model={info} fallback={source.defaults?.(entry.call.id)} />
              </>
            )}
          </span>
        </div>
        {info.status === "running" && source.canStop(entry.call) && (
          <StopButton name={info.name} onStop={() => source.stop(entry.call.id)} />
        )}
      </header>
      {/* Padding sits on the inner box, so a sticky code header sticks at the scroll box's top edge. */}
      <div data-subagent-chat className="min-h-0 flex-1 overflow-y-auto">
        <div className="px-3 py-3">
          <SubagentDefaultsContext.Provider value={source.defaults}>
            <ChatTranscript
              toolNames={source.toolNames}
              messages={messages}
              streaming={running}
              editAndResend={() => false}
              editable={false}
              renderToolCall={source.renderToolCall}
              isStepCall={source.isStepCall}
              stepKind={source.stepKind}
              stepLabel={source.stepLabel}
              showTodoCalls
            />
          </SubagentDefaultsContext.Provider>
        </div>
      </div>
    </div>
  );
}

/**
 * Show the chat's background tasks, or one subagent's own chat. The tab keeps
 * the selected subagent's call id as its ref, so a reload opens it again.
 *
 * Args:
 *   ctx: The pane's context.
 *   tab: The opened tab.
 */
function SubagentsBody({ ctx, tab }: TabProps) {
  const source = useSubagents();
  const select = (ref: string | null) => ctx.setTabRef?.(tab.id, ref);
  const items = source?.items;
  const at = items && tab.ref ? items.findIndex((e) => e.call.id === tab.ref) : -1;
  const entry = items?.[at];
  const earlier = React.useMemo(
    () =>
      items && entry
        ? items
            .slice(at + 1)
            .filter((e) => helperOf(e) === helperOf(entry))
            .reverse()
        : [],
    [items, at, entry],
  );
  return (
    <ListDetail id={source && entry ? entry.call.id : null}>
      {source && entry ? (
        <SubagentDetail
          entry={entry}
          earlier={earlier}
          source={source}
          onBack={() => select(null)}
        />
      ) : (
        <BackgroundList source={source} ctx={ctx} onOpen={select} />
      )}
    </ListDetail>
  );
}

/** Open the Background tasks tab, on one subagent's chat or on the list. */
export function openSubagents(callId: string | null): void {
  openPaneTab({ kind: "subagents", ref: callId, preview: false });
}

function SubagentsLabel({ ctx }: TabProps) {
  const running = useBackgroundRunning(ctx);
  return (
    <>
      <Stack className="size-3.5" aria-hidden />
      {msg("agent.background.tab")}
      {running > 0 && (
        <span data-working-dot className="inline-flex">
          <SidebarRowStatusMark
            status="working"
            label={formatMsg("agent.background.running_count", { count: running })}
          />
        </span>
      )}
    </>
  );
}

/**
 * The Background tasks tab: the chat's shell commands, optimizations and
 * subagents that run in the background, and each subagent's own chat. Its
 * kind stays "subagents", so saved tabs open it again.
 */
export const subagentsTab: TabView = {
  name: () => msg("agent.background.tab"),
  Label: SubagentsLabel,
  Body: SubagentsBody,
};
