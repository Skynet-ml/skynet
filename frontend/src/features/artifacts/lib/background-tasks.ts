// The pure logic of the Background tasks tab: which shell commands of a chat
// still run, the state of each kind of task, and the running count.
// Type imports only, so `node --test` loads it without the `@/` path alias.

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

/** The three kinds of background work that the tab lists. */
export type BackgroundKind = "shell" | "optimization" | "subagent";

/** The state of a row; `running` rows show a live time and Stop. */
export type BackgroundState = "running" | "done" | "failed" | "stopped";

/** A shell command that the agent sent to the background. */
export interface BackgroundShell {
  /** The id of the call that started it. */
  id: string;
  name: string;
  state: BackgroundState;
  startedAt: number;
  /** When it ended; null while it runs, or when nothing gave the end time. */
  endedAt: number | null;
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

const NAME_CHARS = 60;

function shellName(call: AgentToolCall): string {
  const a = args(call);
  const command = str(a.command) ?? str(a.cmd) ?? "";
  const line = str(a.description) ?? command.split("\n").find((l) => l.trim())?.trim() ?? "";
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
};

/**
 * Read the state of the background work that a call started.
 *
 * Args:
 *   call: The call. Its own end is only the end of the launch.
 *
 * Returns:
 *   The work's state, and its end time in epoch ms or null.
 */
export function backgroundOf(call: AgentToolCall): { state: BackgroundState; endedAt: number | null } {
  const { backgroundEnd, backgroundEndedAt } = call.payload ?? {};
  const state = typeof backgroundEnd === "string" ? BACKGROUND_ENDS[backgroundEnd] : undefined;
  if (!state) return { state: "running", endedAt: null };
  return { state, endedAt: typeof backgroundEndedAt === "number" ? backgroundEndedAt : null };
}

/**
 * List the chat's shell commands that run in the background, newest first.
 *
 * A command counts when Claude Code started it with `run_in_background`, or
 * when Skynet's `exec_command` returned while it still ran. The backend saves
 * the end of a Claude Code command on its call. For `exec_command` a chat
 * read gives an end only when the command is no longer held. A later read or
 * stop call of the agent also marks an end, and wins there: it has the exit code.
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
  const execs: Array<{ shell: BackgroundShell; call: AgentToolCall }> = [];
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
        const shell: BackgroundShell = {
          id: call.id,
          name: shellName(call),
          startedAt: call.startedAt,
          ...backgroundOf(call),
        };
        shells.push(shell);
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
        const shell: BackgroundShell = {
          id: call.id,
          name: shellName(call),
          state: "running",
          startedAt: call.startedAt,
          endedAt: null,
        };
        shells.push(shell);
        bySession.set(session, shell);
        execs.push({ shell, call });
        continue;
      }
      if (call.tool === "write_stdin") {
        const session = a.session_id === undefined || a.session_id === null ? null : String(a.session_id);
        if (!session) continue;
        const code = EXEC_EXITED.exec(text)?.[1];
        if (code !== undefined) end(bySession.get(session), code === "0" ? "done" : "failed", call);
        else if (EXEC_UNKNOWN.test(text)) end(bySession.get(session), "done", call);
      }
    }
  }
  for (const { shell, call } of execs) if (shell.state === "running") Object.assign(shell, backgroundOf(call));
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
          prev.endedAt === s.endedAt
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
