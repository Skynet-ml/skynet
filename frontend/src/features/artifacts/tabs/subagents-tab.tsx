"use client";

import * as React from "react";

import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import { SubagentModelChip, subagentModel, type SubagentModel } from "@/shared/ui/agent/subagent-model";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import { transcriptOf, type SubagentItem } from "@/shared/lib/subagent-transcript";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import { AgentRobot, ArrowLeft, Square } from "@/shared/ui/icons";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";

import { EmptyState } from "./empty-state";
import { openPaneTab, type TabProps, type TabView } from "./registry";

/** One subagent call of the chat, with its own calls. */
export type SubagentEntry = SubagentItem;

/**
 * What the chat panel gives the Subagents tab and the strip above its composer
 * (SKY-1341). The chat and the pane are apart in the page, so the chat
 * publishes this and both read it.
 */
export interface SubagentsSource {
  /** The chat's subagent calls, newest first. */
  items: readonly SubagentEntry[];
  /** The main chat's tool rows, so a subagent's chat shows its calls the same way. */
  renderToolCall?: (call: AgentToolCall, ctx: { isRetry: boolean }) => React.ReactNode;
  isStepCall?: (call: AgentToolCall) => boolean;
  stepKind?: (call: AgentToolCall) => ActivityKind;
  stepLabel?: (call: AgentToolCall) => string | null;
  /** The chat's elapsed-time format, so a subagent's time reads as its tool row's. */
  formatElapsed: (ms: number) => string;
  /** Whether the chat can stop this running subagent. */
  canStop: (call: AgentToolCall) => boolean;
  stop: (callId: string) => void;
  stopAll: () => void;
  /** The chat's model and effort: a subagent call that names neither runs at these. */
  defaults?: SubagentModel;
}

let current: SubagentsSource | null = null;
const listeners = new Set<() => void>();

/**
 * Give the chat's subagents to the tab and the strip, or take them away.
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

export type SubagentStatus = "running" | "done" | "failed" | "stopped";

/** What a subagent's row and header show. */
export interface SubagentInfo {
  name: string;
  task: string;
  /** "model · effort", or the one that the call names; empty when it names none. */
  model: string;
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
  return text.split("\n").find((line) => line.trim())?.trim() ?? "";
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
  const task = str(args.task) ?? str(args.prompt) ?? str(args.description) ?? str(call.reason) ?? "";
  const line = str(args.description) ?? firstLine(task);
  const name =
    (line.length > NAME_CHARS ? `${line.slice(0, NAME_CHARS - 1).trimEnd()}…` : line) ||
    msg("agent.subagents.unnamed");
  const { modelId, effort } = subagentModel(args);
  const model = [modelId, effort].filter(Boolean).join(" · ");
  const status: SubagentStatus =
    payload.stopped === true
      ? "stopped"
      : call.status === "running"
        ? "running"
        : call.status === "error"
          ? "failed"
          : "done";
  const end = status === "running" ? Math.max(now, call.startedAt) : call.endedAt;
  const last = children.at(-1);
  // A stopped subagent's result is the backend's English stop report; the status label says it.
  const result = status !== "stopped" && typeof payload.result === "string" ? firstLine(payload.result) : "";
  return {
    name,
    task,
    model,
    modelId,
    effort,
    status,
    elapsedMs: call.startedAt && end ? end - call.startedAt : null,
    activity: status === "running" && last ? (str(last.reason) ?? last.tool) : null,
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
  const running = call.status === "running";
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
        { reasoning: e.text, startedAt: e.at, endedAt: live ? null : e.end, toolsBefore: placed - base },
      ];
    } else cur.content += e.text;
  });
  place(children.length);
  const result =
    call.payload?.stopped !== true && typeof call.payload?.result === "string"
      ? call.payload.result.trim()
      : "";
  if (!running && result && cur.content.trim() !== result) {
    open();
    cur.content = result;
  }
  messages.push(cur);
  return messages;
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

const STATUS_LABEL: Record<SubagentStatus, MessageKey> = {
  running: "agent.subagents.status.running",
  done: "agent.subagents.status.done",
  failed: "agent.subagents.status.failed",
  stopped: "agent.subagents.status.stopped",
};

// The same status colors as optimization and chat rows: a running subagent shows the
// working arc, an ended one a plain dot in its status color.
const STATUS_COLOR: Record<Exclude<SubagentStatus, "running">, string> = {
  done: "var(--status-success)",
  failed: "var(--status-failed)",
  stopped: "var(--status-cancelled)",
};

function StatusDot({ status }: { status: SubagentStatus }) {
  return (
    <span data-status={status} className="inline-flex shrink-0">
      <SidebarRowStatusMark
        status={status === "running" ? "working" : null}
        label={msg(STATUS_LABEL[status])}
        color={status === "running" ? undefined : STATUS_COLOR[status]}
      />
    </span>
  );
}

/** Whether a subagent shows a model chip: its call or the chat names a model or an effort. */
function hasModel(info: SubagentModel, defaults?: SubagentModel): boolean {
  return Boolean(info.modelId ?? info.effort ?? defaults?.modelId ?? defaults?.effort);
}

/** A quiet middle dot between a row's facts. */
function Dot() {
  return (
    <span aria-hidden="true" className="shrink-0 text-muted-foreground/50">
      ·
    </span>
  );
}

function StopButton({ name, onStop, label }: { name: string; onStop: () => void; label: string }) {
  return (
    <button
      type="button"
      onClick={onStop}
      aria-label={formatMsg("agent.subagent.stop_named", { title: name })}
      className="inline-flex shrink-0 cursor-pointer items-center gap-1.5 rounded-md border border-border/60 px-2 py-0.5 text-[0.75rem] text-foreground/80 transition-colors hover:bg-accent"
    >
      <Square className="size-3" aria-hidden="true" />
      {label}
    </button>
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
  return (
    <li data-subagent={entry.call.id} className="flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-accent/50">
      <button
        type="button"
        onClick={onOpen}
        aria-label={formatMsg("agent.subagents.open_named", { title: info.name })}
        className="flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 text-start"
      >
        <span className="flex min-w-0 items-center gap-2 text-sm">
          <StatusDot status={info.status} />
          <span data-name className="min-w-0 flex-1 truncate font-medium">
            {info.name}
          </span>
          {info.elapsedMs !== null && (
            <span data-elapsed className="shrink-0 text-xs text-muted-foreground tabular-nums">
              {source.formatElapsed(info.elapsedMs)}
            </span>
          )}
        </span>
        {detail && (
          <span data-detail className="truncate ps-3.5 text-xs text-muted-foreground">
            {detail}
          </span>
        )}
        {hasModel(info, source.defaults) && (
          <span className="flex min-w-0 items-center ps-3.5 text-[0.6875rem] text-muted-foreground">
            <SubagentModelChip model={info} fallback={source.defaults} />
          </span>
        )}
      </button>
      {info.status === "running" && source.canStop(entry.call) && (
        <StopButton name={info.name} onStop={() => source.stop(entry.call.id)} label={msg("agent.subagents.stop")} />
      )}
    </li>
  );
}

/** Show the empty Subagents tab as the Tasks, Data and Artifacts tabs show theirs. */
function SubagentsEmpty() {
  return <EmptyState icon={AgentRobot} text={formatMsg("artifacts.tab_empty", { tab: msg("agent.subagents.tab") })} />;
}

function SubagentList({ source, onOpen }: { source: SubagentsSource; onOpen: (id: string) => void }) {
  const active = source.items.filter((e) => e.call.status === "running" && e.call.payload?.stopped !== true);
  const ended = source.items.filter((e) => !active.includes(e));
  const now = useNow(active.length > 0);
  if (!source.items.length)
    return <SubagentsEmpty />;
  const section = (key: string, title: string | null, entries: readonly SubagentEntry[], action?: React.ReactNode) =>
    entries.length > 0 && (
      <section data-section={key} className="flex flex-col gap-1">
        {title !== null && (
          <h3 className="flex items-center justify-between gap-2 px-2 text-xs font-medium text-muted-foreground">
            {title}
            {action}
          </h3>
        )}
        <ul className="flex flex-col">
          {entries.map((e) => (
            <SubagentRow key={e.call.id} entry={e} now={now} source={source} onOpen={() => onOpen(e.call.id)} />
          ))}
        </ul>
      </section>
    );
  const stoppable = active.some((e) => source.canStop(e.call));
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-3">
      {section(
        "active",
        msg("agent.subagents.active"),
        active,
        stoppable && <StopAllButton onStop={source.stopAll} />,
      )}
      {/* Finished subagents follow the active ones with no heading of their own. */}
      {section("done", null, ended)}
    </div>
  );
}

function StopAllButton({ onStop }: { onStop: () => void }) {
  return (
    <button
      type="button"
      data-stop-all
      onClick={onStop}
      className="inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-foreground/80 transition-colors hover:bg-accent"
    >
      <Square className="size-3" aria-hidden="true" />
      {msg("agent.subagents.stop_all")}
    </button>
  );
}

function SubagentDetail({
  entry,
  source,
  onBack,
}: {
  entry: SubagentEntry;
  source: SubagentsSource;
  onBack: () => void;
}) {
  const running = entry.call.status === "running";
  const now = useNow(running);
  const info = subagentInfo(entry, now);
  const messages = React.useMemo(() => subagentMessages(entry), [entry]);
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-start gap-2 border-b border-border/40 px-3 py-2">
        <button
          type="button"
          data-back
          onClick={onBack}
          aria-label={msg("agent.subagents.back")}
          className="mt-0.5 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md hover:bg-accent"
        >
          <ArrowLeft className="size-3.5 rtl:-scale-x-100" aria-hidden="true" />
        </button>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span data-name className="truncate text-sm font-medium">
            {info.name}
          </span>
          <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-muted-foreground">
            <span data-status-label={info.status} className="inline-flex shrink-0 items-center gap-1.5">
              <StatusDot status={info.status} />
              <span aria-hidden="true">{msg(STATUS_LABEL[info.status])}</span>
            </span>
            {info.elapsedMs !== null && (
              <>
                <Dot />
                <span className="shrink-0 tabular-nums">{source.formatElapsed(info.elapsedMs)}</span>
              </>
            )}
            {hasModel(info, source.defaults) && (
              <>
                <Dot />
                <SubagentModelChip model={info} fallback={source.defaults} />
              </>
            )}
          </span>
        </div>
        {info.status === "running" && source.canStop(entry.call) && (
          <StopButton name={info.name} onStop={() => source.stop(entry.call.id)} label={msg("agent.subagents.stop")} />
        )}
      </header>
      <div data-subagent-chat className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        <ChatTranscript
          messages={messages}
          streaming={running}
          editAndResend={() => false}
          editable={false}
          renderToolCall={source.renderToolCall}
          isStepCall={source.isStepCall}
          stepKind={source.stepKind}
          stepLabel={source.stepLabel}
        />
      </div>
    </div>
  );
}

/**
 * Show the chat's subagents, or one subagent's own chat. The tab keeps the
 * selected subagent's call id as its ref, so a reload opens it again.
 *
 * Args:
 *   ctx: The pane's context.
 *   tab: The opened tab.
 */
function SubagentsBody({ ctx, tab }: TabProps) {
  const source = useSubagents();
  if (!source) return <SubagentsEmpty />;
  const select = (ref: string | null) => ctx.setTabRef?.(tab.id, ref);
  const entry = tab.ref ? source.items.find((e) => e.call.id === tab.ref) : undefined;
  if (entry) return <SubagentDetail entry={entry} source={source} onBack={() => select(null)} />;
  return <SubagentList source={source} onOpen={select} />;
}

/** Count the chat's subagents: all, working and ended. */
export function subagentCounts(items: readonly SubagentEntry[]): { total: number; working: number; done: number } {
  const working = items.filter((e) => subagentInfo(e, 0).status === "running").length;
  return { total: items.length, working, done: items.length - working };
}

/** Open the Subagents tab, on one subagent's chat or on the list. */
export function openSubagents(callId: string | null): void {
  openPaneTab({ kind: "subagents", ref: callId, preview: false });
}

function SubagentsLabel() {
  const source = useSubagents();
  const working = source ? subagentCounts(source.items).working : 0;
  return (
    <>
      <AgentRobot className="size-3.5" aria-hidden />
      {msg("agent.subagents.tab")}
      {working > 0 && (
        <span data-working-dot className="size-1.5 rounded-full bg-primary">
          <span className="sr-only">{msg("agent.subagents.status.running")}</span>
        </span>
      )}
    </>
  );
}

/** The Subagents tab: the chat's subagents, and each one's own chat (SKY-1341). */
export const subagentsTab: TabView = {
  name: () => msg("agent.subagents.tab"),
  Label: SubagentsLabel,
  Body: SubagentsBody,
};
