import type { SubagentItem, TranscriptEntry } from "@/shared/lib/subagent-transcript";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

export type { SubagentItem, TranscriptEntry } from "@/shared/lib/subagent-transcript";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
export { transcriptOf } from "../../../shared/lib/subagent-transcript.ts";

/**
 * The own calls of each parent, a local CLI subagent or a script of code mode, by the parent's id. A call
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

/**
 * Make a `listSubagents` that returns its last list again while every call and child is the same object.
 *
 * Returns:
 *   The lister. A new list means a subagent call or one of its calls changed.
 */
export function stableSubagentLister(): (messages: readonly AgentMessage[]) => SubagentItem[] {
  let last: SubagentItem[] = [];
  return (messages) => {
    const next = listSubagents(messages);
    const same =
      next.length === last.length &&
      next.every((item, i) => {
        const prev = last[i];
        return (
          prev !== undefined &&
          item.call === prev.call &&
          item.children.length === prev.children.length &&
          item.children.every((child, j) => child === prev.children[j])
        );
      });
    if (!same) last = next;
    return last;
  };
}
