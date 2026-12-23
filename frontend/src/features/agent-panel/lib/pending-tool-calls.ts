import type { AgentToolCall } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { scriptCallIds } from "./code-run.ts";

/**
 * Tool rows the panel shows while the model still writes the call.
 *
 * A tool's `tool_start` arrives only when the tool runs, after the whole model
 * call ends; a slow model (a local CLI subscription) leaves the chat silent
 * until then. A `tool_pending` event adds a row at once; the matching
 * `tool_start` takes that row over. Runtime imports use a `.ts` path, so the
 * unit-test runner can load it.
 */
const PENDING_ID_PREFIX = "pending:";

/** Whether a row is a placeholder from `tool_pending`, with no started call yet. */
export function isPendingToolCall(call: AgentToolCall): boolean {
  return call.id.startsWith(PENDING_ID_PREFIX);
}

/** A running placeholder row for `tool`; `seq` keeps the ids of one turn apart. */
export function pendingToolCall(tool: string, seq: number, now: number): AgentToolCall {
  return {
    id: `${PENDING_ID_PREFIX}${seq}`,
    tool,
    reason: "",
    status: "running",
    startedAt: now,
    endedAt: null,
  };
}

/**
 * Add `call` to the rows: a started call takes over the first placeholder for
 * the same tool, keeping its place and start time; anything else goes last.
 * A subagent's own call (it has a `parentId`) never takes a placeholder: the
 * placeholders belong to the parent's model call.
 */
export function placeToolCall(calls: readonly AgentToolCall[], call: AgentToolCall): AgentToolCall[] {
  const at = isPendingToolCall(call) || call.payload?.parentId
    ? -1
    : calls.findIndex((row) => isPendingToolCall(row) && row.tool === call.tool);
  const placeholder = calls[at];
  if (!placeholder) return [...calls, call];
  const next = calls.slice();
  next[at] = { ...call, startedAt: placeholder.startedAt };
  return next;
}

/** Drop placeholders whose call never started, e.g. when the turn ends. */
export function dropPendingToolCalls(calls: readonly AgentToolCall[]): AgentToolCall[] {
  return calls.filter((row) => !isPendingToolCall(row));
}

/**
 * Lower each thinking segment's `toolsBefore` by the placeholders before it
 * that `calls` will drop. The count includes placeholders, so without this a
 * segment's row lands one tool too late for each placeholder before it once
 * they go. Call it with the rows before the drop.
 */
export function shiftPastDropped<S extends { toolsBefore: number }>(
  calls: readonly AgentToolCall[],
  segments: readonly S[],
): readonly S[] {
  const dropped = calls.flatMap((row, i) => (isPendingToolCall(row) ? [i] : []));
  if (dropped.length === 0) return segments;
  return segments.map((s) => {
    const before = dropped.filter((i) => i < s.toolsBefore).length;
    return before === 0 ? s : { ...s, toolsBefore: s.toolsBefore - before };
  });
}

/**
 * End the rows of a stopped turn: placeholders go, and started calls end now.
 * A subagent or a command says that the user stopped it, as the saved turn does.
 * A stopped stream sends no `tool_end`, and a row left running kept the
 * turn's "Working for" header counting while the agent waited on the user.
 * Work that its CLI runs only during the reply ends with it.
 * A script and its calls did not fail: they end as stopped.
 */
export function stopToolCalls(calls: readonly AgentToolCall[], now: number): AgentToolCall[] {
  const scripts = scriptCallIds(calls);
  return dropPendingToolCalls(calls).map((row) => {
    if (row.status !== "running") {
      if (row.payload?.background !== true || row.payload.stoppable !== false || row.payload.backgroundEnd) return row;
      const lost = { backgroundEnd: "lost", backgroundEndedAt: now, backgroundReason: "cli_closed" };
      return { ...row, payload: { ...row.payload, ...lost } };
    }
    if (row.payload?.kind === "subagent") {
      return { ...row, status: "done", endedAt: now, payload: { ...row.payload, stopped: true } };
    }
    if (row.payload?.kind === "command" || row.tool === "exec_command") {
      const stopped = { background: true, backgroundEnd: "cancelled", backgroundEndedAt: now, backgroundReason: "user" };
      return { ...row, status: "done", endedAt: now, payload: { ...row.payload, ...stopped } };
    }
    return endCutCall(row, scripts, now);
  });
}

/**
 * End the running rows of a turn whose stream failed. Nobody stopped its
 * subagents and commands, so they never read as stopped by the user.
 */
export function failToolCalls(calls: readonly AgentToolCall[], now: number): AgentToolCall[] {
  const scripts = scriptCallIds(calls);
  return calls.map((row) => {
    if (row.status !== "running") return row;
    const work = row.payload?.kind === "subagent" || row.payload?.kind === "command" || row.tool === "exec_command";
    return work ? { ...row, status: "error", endedAt: now } : endCutCall(row, scripts, now);
  });
}

/** End a running row that is no subagent or command: a script and its calls did not fail, another call did. */
function endCutCall(row: AgentToolCall, scripts: ReadonlySet<string>, now: number): AgentToolCall {
  if (!scripts.has(row.id)) return { ...row, status: "error", endedAt: now };
  return { ...row, status: "done", endedAt: now, payload: { ...row.payload, stopped: true } };
}

/**
 * End the rows of a finished turn. A row still running then lost its
 * `tool_end`, and no later event of this stream can end it. Nobody saw such a
 * subagent or command finish, so its row says so and never reads as done.
 */
export function settleToolCalls(calls: readonly AgentToolCall[], now: number): AgentToolCall[] {
  return calls.map((row) => {
    if (row.status !== "running") return row;
    const ended: AgentToolCall = { ...row, status: "done", endedAt: now };
    if (row.payload?.kind !== "subagent" && row.payload?.kind !== "command") return ended;
    const lost = { background: true, backgroundEnd: "lost", backgroundEndedAt: now, backgroundReason: "turn_ended" };
    return { ...ended, payload: { ...row.payload, ...lost } };
  });
}
