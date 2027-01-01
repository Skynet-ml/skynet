/** A request of the agent as the chat shows it: a secret, a link to a computer, a move of the chat, a report of a problem, or a chat that the agent started. */
import type { ChatStreamEvents } from "./chat-stream.ts";
import type { Context } from "./context.ts";
import { id, ORCHESTRATION, type T3TurnItem } from "./t3.ts";
import { LocalChatError } from "./types.ts";

export type AgentRequest = ChatStreamEvents["agent_request"];
export type RequestItem = Extract<T3TurnItem, { type: "secret_request" | "link_request" | "handoff_request" | "feedback_request" | "thread_created" }>;

/**
 * The state of one request. It holds no secret and no pairing code: T3 keeps neither in the item.
 * T3's own failure text stays out too. It is raw English and can name an address.
 */
export function agentRequest(item: RequestItem, chatId: string, answerable: boolean): AgentRequest {
  const base = { id: item.id, chat_id: chatId };
  switch (item.type) {
    case "secret_request":
      return {
        ...base,
        kind: "secret",
        status: item.secretStatus,
        answerable: answerable && item.secretStatus === "pending",
        label: item.label,
        reason: item.reason,
        ...given("url", item.url),
        ...given("placeholder", item.placeholder),
        ...given("delivery", item.delivery),
        ...(item.fields
          ? {
              fields: item.fields.map((field) => ({
                name: field.name,
                label: field.label,
                ...given("placeholder", field.placeholder),
                ...given("secret", field.secret),
                ...given("optional", field.optional),
              })),
            }
          : {}),
      };
    case "link_request":
      return {
        ...base,
        kind: "link",
        status: item.linkStatus,
        answerable: answerable && item.linkStatus === "pending",
        reason: item.reason,
        ...given("url", item.url),
        // Beside an address, nobody checked that this computer answers there.
        ...(item.url === undefined ? { ...given("environment_id", item.environmentId), ...given("label", item.label) } : {}),
        ...given("hint", item.hint),
        ...given("access", item.linkedAccess ?? item.requestedAccess),
        ...given("name", item.linkedLabel),
      };
    case "handoff_request":
      return {
        ...base,
        kind: "handoff",
        status: item.handoffStatus,
        answerable: answerable && item.handoffStatus === "pending",
        ...given("environment_id", item.environmentId),
        ...given("project_id", item.projectId),
        ...given("label", item.label),
        ...given("name", item.acceptedLabel),
      };
    case "feedback_request": {
      const { trace, ...texts } = item.preview;
      return {
        ...base,
        kind: "feedback",
        status: item.feedbackStatus,
        answerable: answerable && item.feedbackStatus === "pending",
        report: {
          ...texts,
          ...(trace ? { outline: steps(trace) } : {}),
          ...(item.conversationTrace ? { conversation: steps(item.conversationTrace) } : {}),
        },
      };
    }
    case "thread_created":
      return { ...base, kind: "chat", status: "created", answerable: false, target_chat_id: item.targetThreadId };
  }
}

/** The request as T3 has it now. A copy in a chat that was split off is not found: only the first chat can answer. */
export async function readAgentRequest({ connection }: Context, chatId: string, requestId: string): Promise<AgentRequest> {
  const threadId = id<never>(chatId);
  // "turnItems" of the chat would give only its last rows, and none of a removed turn.
  const { item } = await connection.call(ORCHESTRATION.getTurnItem, { threadId, itemId: id<never>(requestId) });
  switch (item?.type) {
    case "secret_request":
    case "link_request":
    case "feedback_request":
    case "thread_created":
      return agentRequest(item, chatId, true);
    case "handoff_request": {
      if (item.handoffStatus !== "pending") return agentRequest(item, chatId, true);
      // A rewind removes the turn, but T3 leaves its request open and would still send its instructions to the other computer.
      const { runs } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId, fields: ["runs"] });
      const removed = runs.some((run) => run.id === item.runId && run.status === "rolled_back");
      return agentRequest(removed ? { ...item, handoffStatus: "cancelled" } : item, chatId, true);
    }
    default:
      throw new LocalChatError("not_found", "This chat has no such request.", { reason: "not_found" });
  }
}

type Trace = NonNullable<Extract<T3TurnItem, { type: "feedback_request" }>["conversationTrace"]>;

const steps = ({ entries, truncated }: Trace): NonNullable<AgentRequest["report"]>["outline"] & object => ({
  truncated,
  steps: entries.map(({ durationMs, ...entry }) => ({ ...entry, ...given("duration_ms", durationMs) })),
});

const given = <K extends string, V>(name: K, value: V | undefined) => (value === undefined ? {} : ({ [name]: value } as Record<K, V>));
