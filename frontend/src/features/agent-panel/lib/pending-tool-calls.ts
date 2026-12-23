import type { AgentToolCall } from "@/shared/ui/agent/types";

/**
 * Tool rows the panel shows while the model still writes the call.
 *
 * A tool's `tool_start` arrives only when the tool runs, after the whole model
 * call ends; a slow model (a local CLI subscription) leaves the chat silent
 * until then. A `tool_pending` event adds a row at once; the matching
 * `tool_start` takes that row over. Kept free of runtime imports so the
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
 */
export function stopToolCalls(calls: readonly AgentToolCall[], now: number): AgentToolCall[] {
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
    return { ...row, status: "error", endedAt: now };
  });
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
