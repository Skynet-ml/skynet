/** The goal of a chat, as the CLI keeps it. Skynet shows it as one line above the composer. */
import type { ChatStreamEvents } from "./chat-stream.ts";
import type { T3Projection } from "./t3.ts";

export type ChatGoal = ChatStreamEvents["goal_update"];

export function goalOf(projection: Pick<T3Projection, "thread" | "providerThreads">): ChatGoal | null {
  const goal = projection.providerThreads.find((thread) => thread.id === projection.thread.activeProviderThreadId)?.goal;
  return goal ? { objective: goal.objective, status: goal.status } : null;
}

/** The frame for a goal that changed. An empty objective removes the line. */
export function goalChange(sent: ChatGoal | null, now: ChatGoal | null): ChatGoal | undefined {
  if (sent?.objective === now?.objective && sent?.status === now?.status) return undefined;
  return now ?? { objective: "", status: "" };
}
