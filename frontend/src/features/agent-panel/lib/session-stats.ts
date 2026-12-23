// The numbers /session shows, read from the chat's own messages and its latest context report.

import type { ContextReport } from "@/shared/ui/agent/context-usage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { contextPanel } from "../../../shared/ui/agent/context-usage.ts";
import type { AgentMessage } from "@/shared/ui/agent/types";

export interface SessionStats {
  userMessages: number;
  assistantMessages: number;
  toolCalls: number;
  /** The tokens of the chat's last model call, as the route reported them; null before a report. */
  contextTokens: number | null;
  /** The route's context window; null when the route did not give one. */
  contextWindow: number | null;
  compactions: number;
  /** The chat's billed cost in US cents: every reply and every summary call. */
  cents: number;
}

/** Count a chat's messages, tool calls, compactions and cost; the context comes from `usage`. */
export function sessionStats(
  messages: readonly AgentMessage[],
  usage: ContextReport | null | undefined,
): SessionStats {
  let userMessages = 0;
  let assistantMessages = 0;
  let toolCalls = 0;
  let compactions = 0;
  let cents = 0;
  for (const m of messages) {
    // A summary call that stored no compaction; the turn's stats leave it out, as `compactionCents`.
    cents += m.sideCents ?? 0;
    // Each compaction counts once, from its entry: a turn's stats also hold
    // its compaction's cost, as `compactionCents`, and a turn that stops
    // before `done` has no stats at all.
    if (m.compaction) {
      compactions++;
      cents += m.compaction.cents ?? 0;
    }
    if (m.role === "user") {
      if (!m.hidden && !m.scheduled) userMessages++;
      continue;
    }
    const calls = (m.toolCalls ?? []).filter((c) => c.tool !== "submit");
    if (m.content.trim() || calls.length) assistantMessages++;
    toolCalls += calls.length;
    cents += (m.stats?.cents ?? 0) - (m.stats?.compactionCents ?? 0);
  }
  // The ring's own total, so /session and the ring show the same number.
  const used = contextPanel(usage)?.used;
  const window = usage?.contextWindow;
  return {
    userMessages,
    assistantMessages,
    toolCalls,
    contextTokens: used != null && used >= 0 ? used : null,
    contextWindow: window != null && window > 0 ? window : null,
    compactions,
    cents,
  };
}
