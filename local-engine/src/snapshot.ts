/** What the UI gets when it opens a chat. `stream.ts` and `threads.ts` both use it. */
import type { ChatStreamFrame } from "./chat-stream.ts";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import type { FrameBuilder } from "./frames.ts";
import { goalOf } from "./goal.ts";
import { toSummary } from "./ids.ts";
import {
  DateTime,
  ORCHESTRATION,
  ORCHESTRATION_PROTOCOL_HEADER,
  ORCHESTRATION_PROTOCOL_VERSION,
  applyThreadHistoryPage,
  decodeThreadHistoryPage,
  id,
  type T3Projection,
  type T3TurnItem,
  type ThreadStreamState,
} from "./t3.ts";
import { LocalChatError, type ChatMessage, type ChatSnapshot, type ChatCheckpoint } from "./types.ts";

const PARALLEL_READS = 8;

export type LoadedState = ThreadStreamState & { readonly projection: T3Projection };

/** Reads the bodies that T3 left out and that `builder` needs for its next frames. */
export async function readDetails(connection: T3Connection, projection: T3Projection, builder: FrameBuilder): Promise<ReadonlyMap<string, T3TurnItem>> {
  const missing = [...builder.needsDetails(projection)];
  const details = new Map<string, T3TurnItem>();
  const read = async () => {
    for (let itemId = missing.pop(); itemId !== undefined; itemId = missing.pop()) {
      try {
        const { item } = await connection.call(ORCHESTRATION.getTurnItem, { threadId: projection.thread.id, itemId: id<never>(itemId) });
        if (item) details.set(itemId, item);
      } catch (error) {
        // Without the body the UI shows the short form, which is better than no chat.
        if (!(error instanceof LocalChatError) || error.code === "disconnected") throw error;
        console.warn(`T3 did not give the body of a chat entry: ${error.t3Tag}: ${error.message}`);
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(PARALLEL_READS, missing.length) }, read));
  return details;
}

type WithCheckpoints = Pick<T3Projection, "checkpoints" | "checkpointScopes">;

/** The chat's own checkpoints, which `checkpoints.rewind` accepts. A rewind leaves the later ones behind as `stale`. */
export function usableCheckpoints(projection: WithCheckpoints): T3Projection["checkpoints"][number][] {
  const repositories = new Set(projection.checkpointScopes.filter((scope) => scope.repositoryPath !== undefined).map((scope) => scope.id));
  return projection.checkpoints.filter((checkpoint) => !repositories.has(checkpoint.scopeId) && checkpoint.status !== "stale");
}

export function toCheckpoints(projection: WithCheckpoints): ReadonlyArray<ChatCheckpoint> {
  return usableCheckpoints(projection).map((checkpoint) => ({
    id: checkpoint.id,
    scopeId: checkpoint.scopeId,
    turnId: checkpoint.runId,
    turnNumber: checkpoint.appRunOrdinal ?? checkpoint.ordinalWithinScope,
    ready: checkpoint.status === "ready",
    files: checkpoint.files.map(({ path, kind, additions, deletions }) => ({ path, kind, additions, deletions })),
  }));
}

/** Everything except the messages. */
export function toChatView({ shell }: Context, { projection, historyCursor }: LoadedState): Omit<ChatSnapshot, "messages"> {
  const thread = shell.thread(projection.thread.id);
  const provider = projection.providerThreads.find((entry) => entry.id === projection.thread.activeProviderThreadId);
  const turns = projection.providerSessions.find((session) => session.id === provider?.providerSessionId)?.capabilities.turns;
  return {
    chat: toSummary(thread, shell.folderPath(thread.projectId), shell.noProject(thread.projectId)),
    nativeSessionId: provider?.nativeThreadRef?.nativeId ?? null,
    activeTurnId: thread.activeRunId,
    queued: projection.runs
      .filter((run) => run.status === "queued")
      .sort((a, b) => (a.queuePosition ?? 0) - (b.queuePosition ?? 0))
      .map((run) => {
        const message = projection.messages.find((entry) => entry.id === run.userMessageId);
        const files = (message?.attachments ?? []).map(({ id, name, mimeType }) => ({ id, name, mimeType }));
        return { turnId: run.id, text: message?.text ?? "", held: run.queueHeld === true, ...(files.length ? { files } : {}) };
      }),
    checkpoints: toCheckpoints(projection),
    hasEarlier: historyCursor !== null,
    steer: turns?.supportsActiveSteering ?? null,
    steerFiles: turns ? turns.supportsActiveSteering && turns.activeSteeringAcceptsAttachments !== false : null,
    goal: goalOf(projection),
  };
}

/** Adds the page of turns before the oldest loaded one. */
export async function addEarlierPage(connection: T3Connection, state: LoadedState): Promise<LoadedState> {
  const cursor = state.historyCursor;
  if (cursor === null) return state;
  const { baseUrl, authorization } = connection.http;
  const url = new URL(`/api/orchestration/threads/${encodeURIComponent(state.projection.thread.id)}/history`, baseUrl);
  url.searchParams.set("cursor", cursor);
  let page;
  try {
    const response = await fetch(url, { headers: { authorization, [ORCHESTRATION_PROTOCOL_HEADER]: String(ORCHESTRATION_PROTOCOL_VERSION) } });
    if (!response.ok) throw new LocalChatError("refused", `T3 did not give the older turns (HTTP ${response.status}).`);
    page = await decodeThreadHistoryPage(await response.json());
  } catch (cause) {
    if (cause instanceof LocalChatError) throw cause;
    throw new LocalChatError("disconnected", "The older turns could not be read.", { cause });
  }
  const next = applyThreadHistoryPage(state, cursor, page);
  return { ...next, projection: next.projection ?? state.projection };
}

/** One entry for each user message, and one for each turn's answer. */
export function toMessages(projection: T3Projection, builder: FrameBuilder, details?: ReadonlyMap<string, T3TurnItem>): ReadonlyArray<ChatMessage> {
  const framesByTurn = new Map<string | null, ChatStreamFrame[]>();
  for (const { turnId, frame } of builder.next(projection, details)) {
    const list = framesByTurn.get(turnId) ?? [];
    framesByTurn.set(turnId, list);
    list.push(frame);
  }
  const messages: ChatMessage[] = [];
  const answered = new Set<string | null>();
  for (const { item } of projection.visibleTurnItems) {
    const createdAt = DateTime.formatIso(item.startedAt ?? item.updatedAt);
    if (item.type === "user_message") {
      messages.push({ id: item.messageId, turnId: item.runId, role: "user", createdAt, frames: [], text: item.text });
      continue;
    }
    const frames = framesByTurn.get(item.runId);
    if (!frames || answered.has(item.runId)) continue;
    answered.add(item.runId);
    messages.push({
      id: `answer:${item.runId ?? item.id}`,
      turnId: item.runId,
      role: "assistant",
      createdAt,
      frames,
      text: projection.messages
        .filter((message) => message.role === "assistant" && message.runId === item.runId)
        .map((message) => message.text)
        .join("\n\n"),
    });
  }
  return messages;
}
