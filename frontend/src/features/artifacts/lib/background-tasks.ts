// The pure logic of the Background tasks tab: which shell commands of a chat
// still run, the state of each kind of task, and the running count.
// Type imports only, so `node --test` loads it without the `@/` path alias.

import type { MessageKey } from "@/shared/lib/messages";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

/** The three kinds of background work that the tab lists. */
export type BackgroundKind = "shell" | "optimization" | "subagent";

/** The state of a row; `running` rows show a live time and Stop. `lost`: its owner ended first, so nobody knows the result. */
export type BackgroundState = "running" | "done" | "failed" | "stopped" | "lost";

/** What a call's payload says about the background work that it started. */
export interface BackgroundWork {
  state: BackgroundState;
  /** When it ended, in epoch ms; null while it runs, or when nothing gave the end time. */
  endedAt: number | null;
  /** Why it ended, as the backend names it. */
  reason: string | null;
  exitCode: number | null;
  /** The last output that the backend saved. */
  output: string | null;
}

/** A shell command that the agent sent to the background. */
export interface BackgroundShell extends BackgroundWork {
  /** The id of the call that started it. */
  id: string;
  name: string;
  /** The full command. */
  command: string;
  startedAt: number;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function args(call: AgentToolCall): Record<string, unknown> {
  return (call.payload?.arguments ?? {}) as Record<string, unknown>;
}

function result(call: AgentToolCall): string {
  return typeof call.payload?.result === "string" ? call.payload.result : "";
}

// Claude Code's Bash result for a background command names its shell id.
const CLAUDE_SHELL_ID = /running in background with ID:\s*([A-Za-z0-9_-]+)/;
// Claude Code's tools that read or stop a background shell (old and new names).
const CLAUDE_READ_TOOLS = new Set(["BashOutput", "TaskOutput"]);
const CLAUDE_STOP_TOOLS = new Set(["KillShell", "KillBash", "TaskStop"]);
const CLAUDE_STATUS = /<status>\s*([a-z_]+)\s*<\/status>/;
// Skynet's own exec_command: a command that runs past its wait returns a session id for write_stdin.
const EXEC_RUNNING = /Process running with session ID (\d+)/;
const EXEC_EXITED = /Process exited with code (-?\d+)/;
const EXEC_UNKNOWN = /Unknown session \d+/;
const EXEC_STOPPED = /^Stopped the command with session ID/;
const EXEC_OUTPUT = /(?:^|\n)Output:\n([\s\S]*)$/;

const NAME_CHARS = 60;

function shellCommand(call: AgentToolCall): string {
  const a = args(call);
  return str(a.command) ?? str(a.cmd) ?? "";
}

function shellName(call: AgentToolCall): string {
  const line = str(args(call).description) ?? shellCommand(call).split("\n").find((l) => l.trim())?.trim() ?? "";
  return line.length > NAME_CHARS ? `${line.slice(0, NAME_CHARS - 1).trimEnd()}…` : line;
}

function idArg(call: AgentToolCall): string | null {
  const a = args(call);
  return str(a.shell_id) ?? str(a.bash_id) ?? str(a.task_id);
}

/** Map Claude Code's background shell status to a row state; null while it runs. */
function claudeEnd(status: string): BackgroundState | null {
  if (status === "running") return null;
  if (status === "completed") return "done";
  if (status === "killed" || status === "stopped") return "stopped";
  return "failed";
}

// The end of background work, as the backend saves it on the call that started it.
const BACKGROUND_ENDS: Record<string, BackgroundState> = {
  completed: "done",
  cancelled: "stopped",
  failed: "failed",
  lost: "lost",
};

// The reasons that the state label does not already say.
const REASON_LABEL: Record<string, MessageKey> = {
  app_closed: "agent.background.reason.app_closed",
  chat_rewound: "agent.background.reason.chat_rewound",
  cli_closed: "agent.background.reason.cli_closed",
  folder_changed: "agent.background.reason.folder_changed",
  settings_changed: "agent.background.reason.settings_changed",
  signed_out: "agent.background.reason.signed_out",
  time_limit: "agent.background.reason.time_limit",
  too_many: "agent.background.reason.too_many",
  turn_ended: "agent.background.reason.turn_ended",
};

/**
 * Name why background work ended.
 *
 * Args:
 *   reason: The reason as the backend names it, or null.
 *
 * Returns:
 *   The reason's message key; null when the state label says enough.
 */
export function backgroundReasonLabel(reason: string | null): MessageKey | null {
  return (reason && REASON_LABEL[reason]) || null;
}

/**
 * Read the state of the background work that a call started.
 *
 * Args:
 *   call: The call. Its own end is only the end of the launch.
 *
 * Returns:
 *   The work's state, and what the backend saved about its end.
 */
export function backgroundOf(call: AgentToolCall): BackgroundWork {
  const { backgroundEnd, backgroundEndedAt, backgroundReason, backgroundExitCode, backgroundOutput } =
    call.payload ?? {};
  const state = (typeof backgroundEnd === "string" && BACKGROUND_ENDS[backgroundEnd]) || "running";
  return {
    state,
    endedAt: state !== "running" && typeof backgroundEndedAt === "number" ? backgroundEndedAt : null,
    reason: str(backgroundReason),
    exitCode: typeof backgroundExitCode === "number" ? backgroundExitCode : null,
    output: typeof backgroundOutput === "string" && backgroundOutput ? backgroundOutput : null,
  };
}

/**
 * Tell whether a subagent works on after its launch call ended.
 *
 * Args:
 *   call: The subagent's call.
 *
 * Returns:
 *   True while no end of its work is known.
 */
export function worksInBackground(call: AgentToolCall): boolean {
  return (
    call.payload?.kind === "subagent" &&
    call.payload.background === true &&
    call.payload.stopped !== true &&
    call.status === "done" &&
    backgroundOf(call).state === "running"
  );
}

/**
 * List the chat's shell commands that run in the background, newest first.
 *
 * A command counts when Claude Code started it with `run_in_background`, or
 * when Skynet's `exec_command` returned while it still ran. The backend saves
 * the end of each on its call, and that end wins. A later read or stop call of
 * the agent gives the end only when no end is saved, or when the saved one is
 * `lost`: a chat from before the saved ends has no other sign.
 *
 * Args:
 *   messages: The chat's messages.
 *
 * Returns:
 *   The background commands.
 */
export function listBackgroundShells(messages: readonly AgentMessage[]): BackgroundShell[] {
  const shells: BackgroundShell[] = [];
  const byClaudeId = new Map<string, BackgroundShell>();
  const bySession = new Map<string, BackgroundShell>();
  const started: Array<{ shell: BackgroundShell; saved: BackgroundWork }> = [];
  const start = (call: AgentToolCall): BackgroundShell => {
    const saved = backgroundOf(call);
    const shell: BackgroundShell = {
      ...saved,
      id: call.id,
      name: shellName(call),
      command: shellCommand(call),
      state: "running",
      startedAt: call.startedAt,
      endedAt: null,
      output: saved.output ?? EXEC_OUTPUT.exec(result(call))?.[1] ?? null,
    };
    shells.push(shell);
    started.push({ shell, saved });
    return shell;
  };
  const end = (shell: BackgroundShell | undefined, state: BackgroundState, call: AgentToolCall) => {
    if (!shell || shell.state !== "running") return;
    shell.state = state;
    shell.endedAt = call.endedAt ?? call.startedAt ?? null;
  };
  for (const m of messages) {
    for (const call of m.toolCalls ?? []) {
      const a = args(call);
      const text = result(call);
      if (a.run_in_background === true && call.status !== "error") {
        // A background subagent has its own row.
        if (call.payload?.kind === "subagent") continue;
        const shell = start(call);
        const id = CLAUDE_SHELL_ID.exec(text)?.[1];
        if (id) byClaudeId.set(id, shell);
        continue;
      }
      if (CLAUDE_STOP_TOOLS.has(call.tool) && call.status === "done") {
        const id = idArg(call);
        if (id) end(byClaudeId.get(id), "stopped", call);
        continue;
      }
      if (CLAUDE_READ_TOOLS.has(call.tool)) {
        const id = idArg(call);
        const status = CLAUDE_STATUS.exec(text)?.[1];
        const state = status ? claudeEnd(status) : null;
        if (id && state) end(byClaudeId.get(id), state, call);
        continue;
      }
      if (call.tool === "exec_command") {
        const session = EXEC_RUNNING.exec(text)?.[1];
        if (!session) continue;
        bySession.set(session, start(call));
        continue;
      }
      if (call.tool === "write_stdin" || call.tool === "stop_command") {
        const shell = bySession.get(String(a.session_id ?? ""));
        if (!shell) continue;
        if (call.tool === "stop_command") {
          if (EXEC_STOPPED.test(text)) end(shell, "stopped", call);
          continue;
        }
        const code = EXEC_EXITED.exec(text)?.[1];
        if (code !== undefined) {
          if (shell.state === "running") shell.exitCode = Number(code);
          end(shell, code === "0" ? "done" : "failed", call);
        } else if (EXEC_UNKNOWN.test(text)) end(shell, "lost", call);
        // A read gives newer output than the start did.
        shell.output = EXEC_OUTPUT.exec(text)?.[1] || shell.output;
      }
    }
  }
  for (const { shell, saved } of started) {
    if (saved.state === "running" || (saved.state === "lost" && shell.state !== "running")) continue;
    Object.assign(shell, saved, { output: saved.output ?? shell.output });
  }
  return shells.reverse();
}

/**
 * Make a `listBackgroundShells` that returns its last list again while no row changed.
 *
 * Returns:
 *   The lister. A new list means a row was added or its state changed.
 */
export function stableShellLister(): (messages: readonly AgentMessage[]) => BackgroundShell[] {
  let last: BackgroundShell[] = [];
  return (messages) => {
    const next = listBackgroundShells(messages);
    const same =
      next.length === last.length &&
      next.every((s, i) => {
        const prev = last[i];
        return (
          prev !== undefined &&
          prev.id === s.id &&
          prev.name === s.name &&
          prev.state === s.state &&
          prev.startedAt === s.startedAt &&
          prev.endedAt === s.endedAt &&
          prev.reason === s.reason &&
          prev.exitCode === s.exitCode &&
          prev.output === s.output
        );
      });
    if (!same) last = next;
    return last;
  };
}

/**
 * Map an optimization run's status to a row state.
 *
 * Args:
 *   status: The run's status.
 *   active: Whether the run can still change.
 *
 * Returns:
 *   The row state. Paused and cancelled runs count as stopped.
 */
export function runState(status: string, active: boolean): BackgroundState {
  if (active) return "running";
  if (status === "success" || status === "completed") return "done";
  if (status === "failed" || status === "error") return "failed";
  return "stopped";
}

/**
 * Read a row's elapsed time.
 *
 * Args:
 *   startedAt: The start, in epoch ms; null or 0 when unknown.
 *   endedAt: The end, in epoch ms; null when unknown.
 *   running: Whether the task still runs.
 *   now: The time, in epoch ms.
 *
 * Returns:
 *   The time since the start while it runs, the total time once it ended, or
 *   null when a time is unknown.
 */
export function elapsedMs(startedAt: number | null, endedAt: number | null, running: boolean, now: number): number | null {
  if (!startedAt) return null;
  const end = running ? Math.max(now, startedAt) : endedAt;
  return end === null ? null : end - startedAt;
}

/**
 * Count the rows that still run.
 *
 * Args:
 *   rows: The tab's rows.
 *
 * Returns:
 *   The number of running rows.
 */
export function runningCount(rows: ReadonlyArray<{ state: BackgroundState }>): number {
  return rows.filter((r) => r.state === "running").length;
}
