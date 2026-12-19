import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

/**
 * Each local CLI subagent call's own calls, by the subagent call's id. A call
 * whose parent is not in the same turn stays a top-level call.
 */
export function subagentChildren(messages: readonly AgentMessage[]): Map<string, AgentToolCall[]> {
  const children = new Map<string, AgentToolCall[]>();
  for (const m of messages) {
    const calls = m.toolCalls ?? [];
    const ids = new Set(calls.map((c) => c.id));
    for (const c of calls) {
      const parent = c.payload?.parentId;
      if (typeof parent !== "string" || parent === c.id || !ids.has(parent)) continue;
      const list = children.get(parent);
      if (list) list.push(c);
      else children.set(parent, [c]);
    }
  }
  return children;
}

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
 * Add one text or thinking chunk to a subagent's transcript, as the backend saves it.
 *
 * Args:
 *   entries: The transcript so far.
 *   kind: The chunk's kind.
 *   chunk: The new text.
 *   replace: UTF-16 units of the earlier text that the chunk replaces.
 *   tools: The subagent's own calls so far.
 *   now: The time, in epoch ms.
 *
 * Returns:
 *   The new transcript. A chunk of the same kind with no call between grows the last stretch.
 */
export function addTranscriptChunk(
  entries: readonly TranscriptEntry[],
  kind: TranscriptEntry["kind"],
  chunk: string,
  replace: number,
  tools: number,
  now: number,
): TranscriptEntry[] {
  const last = entries.at(-1);
  if (last && last.kind === kind && last.tools === tools) {
    const kept = replace > 0 ? last.text.slice(0, Math.max(0, last.text.length - replace)) : last.text;
    return [...entries.slice(0, -1), { ...last, text: kept + chunk, end: now }];
  }
  if (!chunk) return [...entries];
  return [...entries, { kind, text: chunk, at: now, end: now, tools }];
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
      typeof e.tools === "number",
  );
}

/** One subagent call of the chat, with its own calls. */
export interface SubagentItem {
  call: AgentToolCall;
  children: readonly AgentToolCall[];
}

/**
 * List every subagent call of the chat, newest first, each with its own calls.
 *
 * Args:
 *   messages: The chat's messages.
 *
 * Returns:
 *   The subagent calls; a call is a subagent when its kind is `subagent`.
 */
export function listSubagents(messages: readonly AgentMessage[]): SubagentItem[] {
  const children = subagentChildren(messages);
  const items: SubagentItem[] = [];
  for (const m of messages) {
    for (const call of m.toolCalls ?? []) {
      if (call.payload?.kind === "subagent") items.push({ call, children: children.get(call.id) ?? [] });
    }
  }
  return items.reverse();
}
