import type { MessageKey } from "@/shared/lib/messages";
import type { AgentToolCall } from "@/shared/ui/agent/types";

/**
 * One stretch of a subagent's text or thinking, as the saved turn keeps it in
 * the subagent call's `payload.transcript` (SKY-1341). `tools` counts the
 * subagent's own calls that started before it, so it keeps its place among them.
 */
export interface TranscriptEntry {
  kind: "text" | "thinking";
  text: string;
  /** When the stretch started and last grew, in epoch ms. */
  at: number;
  end: number;
  tools: number;
}

/**
 * Read a call's saved transcript; entries of another shape drop out.
 *
 * Args:
 *   payload: The subagent call's payload.
 *
 * Returns:
 *   The transcript, oldest first.
 */
export function transcriptOf(payload: Record<string, unknown> | undefined): TranscriptEntry[] {
  const raw = payload?.transcript;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (e): e is TranscriptEntry =>
      typeof e === "object" &&
      e !== null &&
      (e.kind === "text" || e.kind === "thinking") &&
      typeof e.text === "string" &&
      typeof e.tools === "number" &&
      typeof e.at === "number" &&
      typeof e.end === "number",
  );
}

/** The state of background work or a subagent; `running` rows show a live time and Stop. `lost`: its owner ended first, so nobody knows the result. */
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

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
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
  chat_closed: "agent.background.reason.chat_closed",
  chat_rewound: "agent.background.reason.chat_rewound",
  cli_closed: "agent.background.reason.cli_closed",
  connection_lost: "agent.background.reason.connection_lost",
  ends_with_reply: "agent.background.reason.ends_with_reply",
  folder_changed: "agent.background.reason.folder_changed",
  next_message: "agent.background.reason.next_message",
  settings_changed: "agent.background.reason.settings_changed",
  signed_out: "agent.background.reason.signed_out",
  stays_in_source: "agent.background.reason.stays_in_source",
  time_limit: "agent.background.reason.time_limit",
  too_many: "agent.background.reason.too_many",
  turn_ended: "agent.background.reason.turn_ended",
  workspace_closed: "agent.background.reason.workspace_closed",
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

const START_FAILURE_LABEL: Record<string, MessageKey> = {
  credit: "agent.subagent.start_failure.credit",
  not_started: "agent.subagent.start_failure.not_started",
  plan: "agent.subagent.start_failure.plan",
  start: "agent.subagent.start_failure.start",
};

/**
 * Name why a model that the user tagged got no subagent.
 *
 * Args:
 *   call: The subagent call.
 *
 * Returns:
 *   The reason's message key; null for a call whose subagent started.
 */
export function startFailureLabel(call: AgentToolCall): MessageKey | null {
  const failure = str(call.payload?.startFailure);
  return failure ? (START_FAILURE_LABEL[failure] ?? "agent.subagent.start_failure.start") : null;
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
 * Read a subagent's status and end time.
 *
 * Args:
 *   call: The subagent call. A background subagent's call ends at its launch.
 *
 * Returns:
 *   The status, and the end in epoch ms, or null.
 */
export function subagentEnd(call: AgentToolCall): { status: BackgroundState; endedAt: number | null } {
  if (call.payload?.stopped === true) return { status: "stopped", endedAt: call.endedAt };
  if (call.status === "running") return { status: "running", endedAt: null };
  const { state, endedAt } = backgroundOf(call);
  // Skynet stopped watching while the subagent worked: nobody knows its real end, so it did not fail.
  if (call.status === "error" && state === "lost") return { status: "lost", endedAt };
  if (call.status === "error") return { status: "failed", endedAt: call.endedAt };
  if (call.payload?.background !== true) return { status: "done", endedAt: call.endedAt };
  return { status: state, endedAt };
}

/**
 * Tell whether a subagent still waits for free memory on the server, so its model did not start.
 *
 * Args:
 *   call: The subagent call.
 *
 * Returns:
 *   False once the subagent started or ended.
 */
export function waitsForMemory(call: AgentToolCall): boolean {
  return call.payload?.waiting === true && subagentEnd(call).status === "running";
}

/** One subagent call of the chat, with its own calls. */
export interface SubagentItem {
  call: AgentToolCall;
  children: readonly AgentToolCall[];
}
