"use client";

import * as React from "react";

import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import { ArrowLeft, Robot, Square } from "@/shared/ui/icons";

import { openPaneTab, type TabProps, type TabView } from "./registry";

/** One subagent call of the chat, with its own calls. */
export interface SubagentEntry {
  call: AgentToolCall;
  children: readonly AgentToolCall[];
}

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
  /** Whether the chat can stop this running subagent. */
  canStop: (call: AgentToolCall) => boolean;
  stop: (callId: string) => void;
  stopAll: () => void;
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
  status: SubagentStatus;
  /** Elapsed time while it runs, total time when it ended; null with no start time. */
  elapsedMs: number | null;
  settled: number;
  total: number;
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
  const model = [str(args.model), str(args.effort) ?? str(args.reasoning_effort)]
    .filter(Boolean)
    .join(" · ");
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
  const result = typeof payload.result === "string" ? firstLine(payload.result) : "";
  return {
    name,
    task,
    model,
    status,
    elapsedMs: call.startedAt && end ? end - call.startedAt : null,
    settled: children.filter((c) => c.status !== "running").length,
    total: children.length,
    activity: status === "running" && last ? (str(last.reason) ?? last.tool) : null,
    report: status !== "running" && result ? result : null,
  };
}

/** The stored transcript entry of a subagent call (`payload.transcript`), as the backend saves it. */
interface Entry {
  kind: "text" | "thinking";
  text: string;
  at: number;
  end: number;
  tools: number;
}

function transcript(call: AgentToolCall): Entry[] {
  const raw = call.payload?.transcript;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (e): e is Entry =>
      typeof e === "object" &&
      e !== null &&
      (e.kind === "text" || e.kind === "thinking") &&
      typeof e.text === "string" &&
      typeof e.tools === "number",
  );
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
  const entries = transcript(call);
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
  const result = typeof call.payload?.result === "string" ? call.payload.result.trim() : "";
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

/** Format an elapsed time as the chat's tool rows do. */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours) return formatMsg("agent.elapsed.hours", { hours, minutes });
  if (minutes) return formatMsg("agent.elapsed.minutes", { minutes, seconds });
  return formatMsg("agent.elapsed.seconds", { seconds });
}

const STATUS_LABEL: Record<SubagentStatus, MessageKey> = {
  running: "agent.subagents.status.running",
  done: "agent.subagents.status.done",
  failed: "agent.subagents.status.failed",
  stopped: "agent.subagents.status.stopped",
};

const STATUS_DOT: Record<SubagentStatus, string> = {
  running: "bg-primary motion-safe:animate-pulse",
  done: "bg-emerald-500",
  failed: "bg-destructive",
  stopped: "bg-muted-foreground/50",
};

function StatusDot({ status }: { status: SubagentStatus }) {
  return (
    <span data-status={status} className={`size-1.5 shrink-0 rounded-full ${STATUS_DOT[status]}`}>
      <span className="sr-only">{msg(STATUS_LABEL[status])}</span>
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
          <span data-name className="truncate font-medium">
            {info.name}
          </span>
        </span>
        <span className="flex min-w-0 items-center gap-2 ps-3.5 text-xs text-muted-foreground">
          {info.model && (
            <span data-model className="truncate" dir="ltr">
              {info.model}
            </span>
          )}
          {info.elapsedMs !== null && (
            <span data-elapsed className="shrink-0 tabular-nums">
              {formatElapsed(info.elapsedMs)}
            </span>
          )}
          {info.total > 0 && (
            <span data-tools className="shrink-0 font-mono tabular-nums">
              <span aria-hidden="true">
                {info.settled}/{info.total}
              </span>
              <span className="sr-only">
                {formatMsg("agent.subagent.progress", { settled: info.settled, total: info.total })}
              </span>
            </span>
          )}
        </span>
        {detail && (
          <span data-detail className="truncate ps-3.5 text-xs text-muted-foreground/80">
            {detail}
          </span>
        )}
      </button>
      {info.status === "running" && source.canStop(entry.call) && (
        <StopButton name={info.name} onStop={() => source.stop(entry.call.id)} label={msg("agent.subagents.stop")} />
      )}
    </li>
  );
}

function SubagentList({ source, onOpen }: { source: SubagentsSource; onOpen: (id: string) => void }) {
  const active = source.items.filter((e) => e.call.status === "running" && e.call.payload?.stopped !== true);
  const ended = source.items.filter((e) => !active.includes(e));
  const now = useNow(active.length > 0);
  if (!source.items.length)
    return <p className="p-4 text-sm text-muted-foreground">{msg("agent.subagents.empty")}</p>;
  const section = (key: string, title: string, entries: readonly SubagentEntry[], action?: React.ReactNode) =>
    entries.length > 0 && (
      <section data-section={key} className="flex flex-col gap-1">
        <h3 className="flex items-center justify-between gap-2 px-2 text-xs font-medium text-muted-foreground">
          {title}
          {action}
        </h3>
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
      {section("done", msg("agent.subagents.done"), ended)}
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
          <span className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
            {info.model && (
              <span data-model className="truncate" dir="ltr">
                {info.model}
              </span>
            )}
            <span data-status-label={info.status} className="inline-flex shrink-0 items-center gap-1.5">
              <StatusDot status={info.status} />
              <span aria-hidden="true">{msg(STATUS_LABEL[info.status])}</span>
            </span>
            {info.elapsedMs !== null && (
              <span className="shrink-0 tabular-nums">{formatElapsed(info.elapsedMs)}</span>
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
  if (!source) return <p className="p-4 text-sm text-muted-foreground">{msg("agent.subagents.empty")}</p>;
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

/**
 * The line above the chat's composer: how many subagents the chat has, how
 * many work and how many ended, and Stop all. A click opens the Subagents tab.
 */
export function SubagentsStrip() {
  const source = useSubagents();
  if (!source?.items.length) return null;
  const counts = subagentCounts(source.items);
  const stoppable = source.items.some((e) => e.call.status === "running" && source.canStop(e.call));
  return (
    <div data-subagents-strip className="mb-2 flex items-center gap-2 px-2 text-xs text-muted-foreground">
      <button
        type="button"
        onClick={() => openSubagents(null)}
        className="inline-flex min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1 py-0.5 hover:bg-accent hover:text-foreground"
      >
        <Robot className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="truncate">{formatMsg("agent.subagents.summary", counts)}</span>
      </button>
      {counts.working > 0 && stoppable && <StopAllButton onStop={source.stopAll} />}
    </div>
  );
}

function SubagentsLabel() {
  const source = useSubagents();
  const working = source ? subagentCounts(source.items).working : 0;
  return (
    <>
      <Robot className="size-3.5" aria-hidden />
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
