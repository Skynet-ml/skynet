/** What the open chat does at one moment, in the few facts that a screen reader needs. */

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

export interface ChatMoment {
  /** Which chat it is. A change makes the next moment silent. */
  chat: string;
  state: "idle" | "working" | "approval" | "input" | "done" | "failed" | "stopped";
  /** The open request. A new one is told again. */
  request: string | null;
  /** The finished messages that the agent wrote between its steps in the last turn. */
  messages: Array<{ id: string; text: string }>;
  /** The steps of the last turn. A null label is the agent's thinking. */
  steps: Array<{ id: string; label: string | null }>;
}

export interface ChatMomentInput {
  chat: string;
  status: "idle" | "streaming" | "queued" | "done" | "error";
  approval: string | null;
  input: string | null;
  messages: readonly AgentMessage[];
  stepLabel: (call: AgentToolCall) => string;
}

function stateOf({ status, approval, input }: ChatMomentInput, last?: AgentMessage) {
  if (approval !== null) return "approval";
  if (input !== null) return "input";
  if (status === "streaming" || status === "queued") return "working";
  if (status === "error") return "failed";
  if (status === "done") return "done";
  if (!last) return "idle";
  // Only a turn that ran to its end has stats; the user stopped the others.
  return last.stats ? "done" : "stopped";
}

export function chatMoment(input: ChatMomentInput): ChatMoment {
  const index = input.messages.length - 1;
  const newest = input.messages[index];
  const last = newest?.role === "assistant" ? newest : undefined;
  const calls = last?.toolCalls ?? [];
  const narration = last?.narration ?? [];
  const thinking = last?.thinkingSegments ?? [];
  return {
    chat: input.chat,
    state: stateOf(input, last),
    request: input.approval ?? input.input,
    // A part can still grow until a later step or part follows it.
    messages: narration.flatMap((part, i) =>
      part.text.trim() && (i < narration.length - 1 || calls.length > part.toolsBefore)
        ? [{ id: `${index}:${i}`, text: part.text.trim() }]
        : [],
    ),
    steps: [
      ...thinking.map((_, i) => ({ id: `${index}:thinking:${i}`, label: null })),
      ...calls
        .filter((call) => call.status !== "error")
        .map((call) => ({ id: call.id, label: input.stepLabel(call) })),
    ],
  };
}
