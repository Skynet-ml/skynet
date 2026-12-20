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

/** One subagent call of the chat, with its own calls. */
export interface SubagentItem {
  call: AgentToolCall;
  children: readonly AgentToolCall[];
}
