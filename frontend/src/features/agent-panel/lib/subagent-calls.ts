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
