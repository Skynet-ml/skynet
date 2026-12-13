import type { AgentMessage, QuestionChoice } from "@/shared/ui/agent/types";

export const ASK_USER_TOOL = "ask_user";

/** The question and answers an assistant message showed, or null when it asked none. */
function shownQuestion(
  message: AgentMessage | undefined,
): { question: string; options: QuestionChoice[] } | null {
  if (message?.role !== "assistant") return null;
  const call = [...(message.toolCalls ?? [])]
    .reverse()
    .find((c) => c.tool === ASK_USER_TOOL && c.status === "done");
  const result = call?.payload?.result;
  if (!result || typeof result !== "object") return null;
  const { question, options: raw } = result as Record<string, unknown>;
  if (!Array.isArray(raw)) return null;
  const options = raw.flatMap((item): QuestionChoice[] => {
    if (!item || typeof item !== "object") return [];
    const { label, description } = item as Record<string, unknown>;
    if (typeof label !== "string" || !label.trim()) return [];
    return [
      {
        label: label.trim(),
        description: typeof description === "string" ? description.trim() : "",
      },
    ];
  });
  if (options.length < 2) return null;
  return { question: typeof question === "string" ? question.trim() : "", options };
}

/**
 * The answers the agent offered with the question that ended the chat, or
 * null once the user replied, the turn still runs, or the turn asked nothing.
 */
export function askedChoices(messages: readonly AgentMessage[]): QuestionChoice[] | null {
  return shownQuestion(messages[messages.length - 1])?.options ?? null;
}

/**
 * The question a user message answers by one of its offered answers, as
 * Claude Code shows it after a pick; null for a typed reply, or a reply with
 * attachments, because the card cannot show them.
 */
export function answeredQuestion(
  messages: readonly AgentMessage[],
  userIndex: number,
): { question: string; answer: string } | null {
  const reply = messages[userIndex];
  if (reply?.role !== "user" || reply.media?.length) return null;
  let before = userIndex - 1;
  while (before >= 0 && messages[before]?.hidden) before--;
  const shown = shownQuestion(messages[before]);
  const answer = reply.content.trim();
  if (!shown?.question || !shown.options.some((o) => o.label === answer)) return null;
  return { question: shown.question, answer };
}
