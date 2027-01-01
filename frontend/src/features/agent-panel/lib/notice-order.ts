import type { AgentMessage, ProviderNotice } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { isTodoTool } from "../../../shared/lib/todo-tools.ts";

/**
 * Each CLI info notice goes before the first top-level call that started after
 * it, so a turn reads in the order it ran, as T3 Code's work log does. A notice
 * with no later call stays in the turn's trailing parts. So do warnings,
 * errors and a server's sign-in: a call can sit in a closed step group, which would hide them.
 */
export function noticesBeforeCalls(messages: readonly AgentMessage[]): Map<string, ProviderNotice[]> {
  const before = new Map<string, ProviderNotice[]>();
  for (const m of messages) {
    const calls = m.toolCalls ?? [];
    const ids = new Set(calls.map((c) => c.id));
    // The bubble hides to-do list calls, nested calls and an error call that a later run of its
    // tool replaced, so a notice anchored to one of them would show nowhere.
    const topLevel = calls.filter((c, i) => {
      if (isTodoTool(c.tool)) return false;
      const parent = c.payload?.parentId;
      if (typeof parent === "string" && parent !== c.id && ids.has(parent)) return false;
      return !(
        c.status === "error" &&
        calls.slice(i + 1).some((later) => later.tool === c.tool && (later.status === "done" || later.status === "running"))
      );
    });
    for (const n of m.notices ?? []) {
      const at = n.at;
      if (at === undefined || n.level !== "info" || n.mcpSignIn) continue;
      const next = topLevel.find((c) => c.startedAt >= at);
      if (!next) continue;
      const list = before.get(next.id);
      if (list) list.push(n);
      else before.set(next.id, [n]);
    }
  }
  return before;
}

/** The notices that no later call took: they show after the turn's calls. */
export function trailingNotices(message: AgentMessage): ProviderNotice[] {
  const placed = new Set([...noticesBeforeCalls([message]).values()].flat());
  return (message.notices ?? []).filter((n) => !placed.has(n));
}

/**
 * A retry notice whose turn went on reads "Provider recovered", as in T3 Code:
 * a call started after it, or the turn ended with a reply and no later error
 * or retry.
 */
export function noticeRecovered(notice: ProviderNotice, message: AgentMessage, streaming: boolean): boolean {
  if (notice.kind !== "retry" || notice.at === undefined) return false;
  const at = notice.at;
  const later = (message.notices ?? []).filter((n) => n !== notice && (n.at ?? 0) >= at);
  if (later.some((n) => n.kind === "retry" || n.level === "error")) return false;
  if ((message.toolCalls ?? []).some((c) => c.startedAt >= at)) return true;
  return !streaming && message.content.trim().length > 0;
}
