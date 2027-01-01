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

/** The error code of a stream that broke off, as opposed to an error that the server sent. */
export const CONNECTION_LOST = "connection_lost";

/** The error code of a stream that the server ended because the chat was deleted, in this page or another one. */
export const CHAT_DELETED = "agent.conversation.deleted";

/** Why a turn ended on screen. The page cannot see that a server quit, so that is a lost connection here. */
export type LiveTurnCause = "stopped" | "failed" | typeof CONNECTION_LOST;

/** The cause of a turn that ended with an error. The server stops a deleted chat's work, as the user's Stop does. */
export function errorCause(code: string | undefined): LiveTurnCause {
  if (code === CHAT_DELETED) return "stopped";
  return code === CONNECTION_LOST ? CONNECTION_LOST : "failed";
}

/** Background work that its CLI runs only during the reply, and that did not end yet. */
const endsWithReply = ({ payload }: AgentToolCall) =>
  payload?.background === true && payload.stoppable === false && !payload.backgroundEnd;

/** Whether the row still works when its turn is cut off. */
export const isOpenCall = (row: AgentToolCall): boolean => row.status === "running" || endsWithReply(row);

/**
 * End the rows of a turn that did not finish: placeholders go, and started calls end now.
 * A cut-off stream sends no `tool_end`, and a row left running kept the turn's "Working for"
 * header counting. Each row gets the state and reason that the backend saves for the same
 * cause (`background_end` and `_end_cut_call`), so a reload shows the same.
 * Work that its CLI runs only during the reply ends with it.
 * A script and its calls did not fail: they end as stopped.
 */
export function endToolCalls(calls: readonly AgentToolCall[], cause: LiveTurnCause, now: number): AgentToolCall[] {
  const scripts = scriptCallIds(calls);
  return dropPendingToolCalls(calls).map((row) => {
    if (row.status !== "running") {
      if (!endsWithReply(row)) return row;
      const backgroundReason = cause === CONNECTION_LOST ? CONNECTION_LOST : "cli_closed";
      const lost = { backgroundEnd: "lost", backgroundEndedAt: now, backgroundReason };
      return { ...row, payload: { ...row.payload, ...lost } };
    }
    const subagent = row.payload?.kind === "subagent";
    const command = row.payload?.kind === "command" || row.tool === "exec_command";
    // The user's Stop ends an image that an agent makes; that is no error.
    const stoppedImage = cause === "stopped" && row.payload?.kind === "image_generation";
    if (stoppedImage || (scripts.has(row.id) && !(subagent || command))) {
      return { ...row, status: "done", endedAt: now, payload: { ...row.payload, stopped: true } };
    }
    if (cause === "failed" || !(subagent || command)) return { ...row, status: "error", endedAt: now };
    const end =
      cause === "stopped"
        ? { backgroundEnd: "cancelled", backgroundReason: "user" }
        : { backgroundEnd: "lost", backgroundReason: CONNECTION_LOST };
    if (command) {
      const payload = { ...row.payload, background: true, ...end, backgroundEndedAt: now };
      return { ...row, status: "done", endedAt: now, payload };
    }
    if (cause === "stopped") {
      return { ...row, status: "done", endedAt: now, payload: { ...row.payload, stopped: true } };
    }
    // Nobody knows when a lost subagent ended.
    return { ...row, status: "error", endedAt: row.startedAt, payload: { ...row.payload, ...end } };
  });
}

/** End the rows that a turn left open before the user steered it. Its last message ends on its own. */
export function endSteeredCalls<M extends { toolCalls?: readonly AgentToolCall[] }>(
  messages: readonly M[],
  cause: LiveTurnCause,
  now: number,
): M[] {
  return messages.map((message, i) =>
    i < messages.length - 1 && message.toolCalls?.some(isOpenCall)
      ? { ...message, toolCalls: endToolCalls(message.toolCalls, cause, now) }
      : message,
  );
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
