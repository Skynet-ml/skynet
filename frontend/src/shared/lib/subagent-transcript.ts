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

/** The state of background work or a subagent; `running` rows show a live time and Stop. */
export type BackgroundState = "running" | "done" | "failed" | "stopped";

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
  if (call.status === "error") return { status: "failed", endedAt: call.endedAt };
  if (call.payload?.background !== true) return { status: "done", endedAt: call.endedAt };
  const { state, endedAt } = backgroundOf(call);
  return { status: state, endedAt };
}

/** One subagent call of the chat, with its own calls. */
export interface SubagentItem {
  call: AgentToolCall;
  children: readonly AgentToolCall[];
}
