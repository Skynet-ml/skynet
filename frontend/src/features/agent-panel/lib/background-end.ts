// The end of work that a call left running, put on that call. Type imports only
// besides the transcript reader, so `node --test` loads it without the `@/` path alias.

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

import type { BackgroundEndPayload } from "./stream";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { transcriptOf } from "../../../shared/lib/subagent-transcript.ts";

/**
 * Put the end of background work on the call that started it, as the backend saves it.
 *
 * Args:
 *   messages: The chat's messages.
 *   end: The end. A subagent's report becomes the last text of its transcript.
 *
 * Returns:
 *   The messages; the same ones when no call has the id.
 */
export function withBackgroundEnd(messages: AgentMessage[], end: BackgroundEndPayload): AgentMessage[] {
  const { id, backgroundReport: report, ...rest } = end;
  if (!messages.some((m) => m.toolCalls?.some((c) => c.id === id))) return messages;
  const ended = (call: AgentToolCall, siblings: readonly AgentToolCall[]): AgentToolCall => {
    const payload: Record<string, unknown> = { ...call.payload, ...rest };
    const transcript = transcriptOf(call.payload);
    const last = transcript.at(-1);
    if (report && !(last?.kind === "text" && last.text.trim() === report)) {
      const at = end.backgroundEndedAt ?? Date.now();
      const tools = siblings.filter((c) => c.payload?.parentId === id).length;
      payload.transcript = [...transcript, { kind: "text", text: report, at, end: at, tools }];
    }
    return { ...call, payload };
  };
  return messages.map((m) =>
    m.toolCalls?.some((c) => c.id === id)
      ? { ...m, toolCalls: m.toolCalls.map((c, _, all) => (c.id === id ? ended(c, all) : c)) }
      : m,
  );
}

/**
 * Put on a subagent call whether it waits for free memory, as the backend saves it.
 *
 * Args:
 *   messages: The chat's messages.
 *   id: The subagent's call.
 *   waiting: Whether it waits now.
 *
 * Returns:
 *   The messages; the same ones when no call has the id.
 */
export function withSubagentWaiting(messages: AgentMessage[], id: string, waiting: boolean): AgentMessage[] {
  if (!messages.some((m) => m.toolCalls?.some((c) => c.id === id))) return messages;
  return messages.map((m) =>
    m.toolCalls?.some((c) => c.id === id)
      ? {
          ...m,
          toolCalls: m.toolCalls.map((c) => (c.id === id ? { ...c, payload: { ...c.payload, waiting } } : c)),
        }
      : m,
  );
}
