/** The chats that belong together: a chat, its parent, its forks and side chats, and the agents that it started. */
import type { Context } from "./context.ts";
import { fromModelSelection, toSummary } from "./ids.ts";
import {
  DateTime,
  ORCHESTRATION,
  canStopNativeSubagent,
  deriveThreadRelationshipGraph,
  id,
  immediateThreadRelationships,
  isParentThreadRelationship,
  orderWebThreadLineageRows,
  resolveMergeBackTargetThreadId,
  selectLatestSubagentsByChildThread,
  threadRelationshipRowStatus,
} from "./t3.ts";
import type { ChatFamily, FamilyMember, FamilyStatus, ThreadsApi } from "./types.ts";

/** T3 gives one text for the state of a chat, of an agent and of a transfer. */
function toFamilyStatus(status: string | null): FamilyStatus {
  switch (status) {
    case "pending":
    case "queued":
    case "preparing":
    case "starting":
      return "queued";
    case "running":
    case "waiting":
    case "completed":
    case "failed":
      return status;
    case "error":
      return "failed";
    case "cancelled":
    case "interrupted":
    case "rolled_back":
      return "stopped";
    default:
      return "idle";
  }
}

export async function readFamily({ connection, shell }: Context, chatId: string): Promise<ChatFamily> {
  await shell.ready();
  const threadId = id<never>(chatId);
  // The list learns of a new agent a moment after the parent does. This call already has it.
  const family = await connection.call(ORCHESTRATION.getThreadFamily, { threadId });
  if (!family.threads.some((thread) => thread.id === chatId)) shell.thread(chatId);
  const projection = await connection.call(ORCHESTRATION.getThreadProjection, { threadId });
  const graph = deriveThreadRelationshipGraph({ threads: [...shell.threads(), ...family.threads], projection });
  const mergeBackInto = resolveMergeBackTargetThreadId(projection);
  const rows = orderWebThreadLineageRows({
    graph,
    rows: immediateThreadRelationships(graph, threadId),
    currentThreadId: threadId,
    mergeTargetThreadId: mergeBackInto,
  });
  const agents = selectLatestSubagentsByChildThread(projection.subagents);
  const unlisted = rows.filter((row) => graph.nodes.get(row.threadId)?.missing).map((row) => row.threadId);
  const titles: Readonly<Record<string, string>> = unlisted.length === 0 ? {} : await connection.call(ORCHESTRATION.getThreadTitles, { threadIds: unlisted });

  const members = rows.flatMap((row): FamilyMember[] => {
    const thread = graph.nodes.get(row.threadId)?.thread ?? null;
    const isParent = isParentThreadRelationship(row.edge, threadId);
    const agent = !isParent && row.edge.kind === "subagent" ? agents.get(row.threadId) : undefined;
    const exists = thread !== null || titles[row.threadId] !== undefined;
    const title = agent?.title ?? thread?.title ?? titles[row.threadId] ?? null;
    const status = toFamilyStatus(threadRelationshipRowStatus(graph, row));
    const active = status === "queued" || status === "running" || status === "waiting";
    // As in T3: a finished agent whose chat is gone, and a transfer with no known chat, say nothing.
    if (!exists && (row.edge.kind === "transfer" || !active)) return [];
    const startedAt = agent?.startedAt ?? null;
    return [
      {
        chatId: row.threadId,
        relation: isParent ? "parent" : row.edge.kind === "subagent" ? (agent?.origin === "provider_native" ? "subagent" : "delegated") : row.edge.kind === "transfer" ? "transfer" : "fork",
        title,
        sideChat: thread !== null && toSummary(thread, "").sideChat,
        status,
        model: agent?.model ?? (thread ? fromModelSelection(thread.modelSelection).model : null),
        createdAt: thread ? DateTime.formatIso(thread.createdAt) : null,
        startedAt: startedAt && DateTime.formatIso(startedAt),
        completedAt: agent?.completedAt ? DateTime.formatIso(agent.completedAt) : null,
        subagentId: agent?.id ?? null,
        cardId: (agent && projection.turnItems.findLast((item) => item.type === "subagent" && item.subagentId === agent.id)?.id) ?? null,
        canStop: active && startedAt !== null && agent !== undefined && agent.runId !== null && (agent.origin === "app_owned" || canStopNativeSubagent(agent)),
        wakesParent: agent?.origin === "app_owned" ? (agent.completionWake ?? "settled_only") : null,
        archived: thread !== null && thread.archivedAt !== null,
        exists,
      },
    ];
  });
  return { mergeBackInto, members };
}

export function createNativeWork({ connection }: Pick<Context, "connection">): Pick<ThreadsApi, "nativeWork"> {
  return {
    async nativeWork(chatId) {
      const { children } = await connection.call(ORCHESTRATION.getNativeChildWork, { threadId: id<never>(chatId) });
      return children.map(({ conversationId, role, prompt, truncated, steps }) => ({
        conversationId,
        role,
        prompt,
        truncated,
        steps: steps?.map(({ index, type, status, text, toolCalls }) => ({ index, type, status, text, toolCalls: toolCalls.map(({ name, input }) => ({ name, input })) })) ?? null,
      }));
    },
  };
}
