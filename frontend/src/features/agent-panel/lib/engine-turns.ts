/** Runs the setup chat's turns on the local chat engine, and gives their events to the chat's present handlers. */
import { engineCall, EngineError, engineWatch, startEngineTurn } from "@/features/local-engine";
import { engineChatResumed, isKnownEngineChat } from "@/features/local-engine/chats";
import { createEngineTurns, engineMsg, isLost, type TurnSink } from "@/features/local-engine/turns";
import { hostCliProvider, isHostCliModelId } from "@/features/local-runtime";
import type { ApiSource } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { asWritten } from "@/shared/ui/agent/model-parts";
import type { PendingMessage, SteerChannel } from "@/shared/ui/agent/steer-queue";
import type { AgentMessage } from "@/shared/ui/agent/types";
import { skynetDecides } from "./engine-tool-cards";
import { accountOf, engineFiles, engineTurn } from "./engine-turn-input";
import { CONNECTION_LOST } from "./pending-tool-calls";
import type { GeneralistAgentHandlers, GeneralistAgentRequest } from "./stream";
import { dispatchGeneralistEvent } from "./stream-events";
import type { ApprovalChoice } from "./types";
import { answerFiles } from "./window-files";

const QUEUE_WAIT_MS = 3_000;

const turns = createEngineTurns({
  call: engineCall,
  watch: (chatId, onUpdate, onError) => engineWatch("stream", "open", [chatId], onUpdate, onError),
  start: startEngineTurn,
});

/** The turns whose files and model are not ready yet; true when the user stopped one. */
const preparing = new Map<string, boolean>();

/** Whether a turn runs on the engine. The linked web account never does. */
export function onEngine(source: ApiSource, chatId: string | null | undefined, model?: string | null): boolean {
  return source === "local" && isLocalMode() && (isHostCliModelId(model) || isKnownEngineChat(chatId));
}

/**
 * Leaves out the CLI's card for a call that Skynet's own gate asks about, so that the user answers one time. The CLI
 * gets a yes for this one call only, and Skynet's card decides.
 */
function withSkynetGate(chatId: string, onEvent: TurnSink["onEvent"]): TurnSink["onEvent"] {
  const held = new Set<string>();
  return (event, data) => {
    const id = String(data.id);
    if (event === "approval_resolved" || event === "approval_expired") {
      if (held.delete(id)) return;
    }
    if (event !== "pending_approval" || data.kind !== "mcp_tool") return onEvent(event, data);
    // A reconnect gives each open card again.
    if (held.has(id)) return;
    held.add(id);
    void skynetDecides(chatId, String(data.tool), data.arguments)
      .then((decides) => decides && turns.approve(id, true, "once"))
      .catch(() => false)
      .then((accepted) => {
        if (!accepted && held.delete(id)) onEvent(event, data);
      });
  };
}

/** The files of the messages that this window sent into a running turn, by the id of the message. */
const steeredMedia = new Map<string, NonNullable<AgentMessage["media"]>>();

function sinkOf(handlers: GeneralistAgentHandlers): TurnSink {
  let any = false;
  const onError = (message: string, code: string) => {
    if (code === "connection_lost") {
      const text = any ? "auto.features.agent.panel.lib.stream.literal.3" : "auto.features.agent.panel.lib.stream.literal.1";
      handlers.onError(msg(text), CONNECTION_LOST);
    } else if (code === "edit_refused" || code === "edit_running") handlers.onError(engineMsg(`local_engine.turn.${code}`), "refused");
    else handlers.onError(message, code === "not_found" ? "agent.conversation.not_found" : code);
  };
  return {
    signal: handlers.signal,
    onEvent: (event, data) => {
      any = true;
      const media = event === "steer_applied" ? steeredMedia.get(String((data.ids as string[])[0])) : undefined;
      dispatchGeneralistEvent(handlers, event, media ? { ...data, media } : data, () => msg("auto.features.agent.panel.lib.stream.literal.2"));
    },
    onFollow: handlers.onFollow,
    onReplay: handlers.onReplay,
    onReconnect: handlers.onReconnect,
    onGone: async (conversationId, hadEvents) => {
      const code = await handlers.onGone?.({ conversationId, hadEvents });
      if (code) handlers.onError(msg("auto.features.agent.panel.lib.stream.literal.3"), code);
    },
    onError,
  };
}

/** Tells the user at the start of the turn when the CLI could not continue the session of an old chat. */
function withLostSession(chatId: string, onEvent: TurnSink["onEvent"]): TurnSink["onEvent"] {
  return (event, data) => {
    onEvent(event, data);
    if (event !== "conversation_meta") return;
    void engineChatResumed(chatId).then((resumed) => {
      if (resumed !== false) return;
      onEvent("provider_notice", {
        level: "warning",
        kind: "session_lost",
        message: engineMsg("local_engine.chat.session_lost"),
      });
    });
  };
}

/** Links the pull request that the user checked out for a new chat, as soon as the chat is there. */
function withPullRequest(chatId: string, url: string, onEvent: TurnSink["onEvent"]): TurnSink["onEvent"] {
  let linked = false;
  return (event, data) => {
    onEvent(event, data);
    // The start of the turn and its stream both give this event.
    if (linked || event !== "conversation_meta") return;
    linked = true;
    void engineCall("pullRequests", "link", chatId, url).catch(() =>
      onEvent("provider_notice", {
        level: "warning",
        kind: "pull_request_link",
        message: msg("agent.worktree.pull.link_failed"),
      }),
    );
  };
}

/** Gives an account switch the names that Skynet's account picker uses. */
function withAccountNames(model: string | undefined, onEvent: TurnSink["onEvent"]): TurnSink["onEvent"] {
  const provider = hostCliProvider(model);
  return (event, data) =>
    onEvent(
      event,
      event === "account_switched" && provider ? { ...data, provider, to: accountOf(provider, String(data.to)) } : data,
    );
}

export async function runEngineTurn(req: GeneralistAgentRequest, handlers: GeneralistAgentHandlers): Promise<void> {
  const sink = sinkOf(handlers);
  const steerKey = req.steer_key ?? crypto.randomUUID();
  preparing.set(steerKey, false);
  let turn;
  try {
    turn = await engineTurn({ ...req, steer_key: steerKey });
    if (preparing.get(steerKey)) return;
  } catch (error) {
    if (!handlers.signal?.aborted) {
      if (isLost(error)) sink.onError("", "connection_lost");
      else sink.onError(error instanceof Error ? error.message : String(error), error instanceof EngineError ? error.code : "");
    }
    return;
  } finally {
    preparing.delete(steerKey);
  }
  const { moves, isNew, input } = turn;
  const pull = isNew ? req.workspace?.pull_request : null;
  const gated = withSkynetGate(input.chatId, sink.onEvent);
  const named = withAccountNames(req.model, pull ? withPullRequest(input.chatId, pull, gated) : gated);
  await turns.run(steerKey, input, { ...sink, onEvent: moves ? withLostSession(input.chatId, named) : named }, turn);
}

/** Follows a turn that runs already, for example after a reload. */
export const joinEngineTurn = (
  steerKey: string,
  chatId: string,
  turnId: string,
  handlers: GeneralistAgentHandlers,
): Promise<void> => {
  const sink = sinkOf(handlers);
  return turns.join(steerKey, chatId, turnId, { ...sink, onEvent: withSkynetGate(chatId, sink.onEvent) });
};

/** Whether this window started or follows the turn on the engine. */
export const isEngineTurn = (steerKey: string): boolean => preparing.has(steerKey) || turns.has(steerKey);

/** The message of each turn that goes to the engine's queue now. */
const queueing = new Map<string, Promise<unknown>>();
const queueListeners = new Set<() => void>();

/** Calls back after this window puts a message in the queue of a chat. */
export function onEngineQueued(listener: () => void): () => void {
  queueListeners.add(listener);
  return () => queueListeners.delete(listener);
}

/** Puts a follow-up in the engine's queue. False when the engine refuses it. */
async function queueOnEngine(
  steerKey: string,
  request: GeneralistAgentRequest,
  open: () => boolean,
): Promise<boolean> {
  const turn = await engineTurn(request).catch(() => null);
  if (!turn) return false;
  const sent = turns.queue(turn.input, open);
  queueing.set(steerKey, sent.catch(() => {}));
  try {
    const taken = await sent;
    if (taken) queueListeners.forEach((listener) => listener());
    return taken;
  } catch (error) {
    // Only a clear refusal proves that the message is not in the queue.
    if (["disconnected", "internal", undefined].includes((error as { code?: string }).code)) throw error;
    return false;
  } finally {
    queueing.delete(steerKey);
  }
}

export async function stopEngineTurn(steerKey: string): Promise<void> {
  // A message that arrives after the stop would start a new turn, and one before it is held.
  const sent = queueing.get(steerKey);
  if (sent) await Promise.race([sent, new Promise((resolve) => setTimeout(resolve, QUEUE_WAIT_MS))]);
  if (preparing.has(steerKey)) preparing.set(steerKey, true);
  // The chat shows the stop already, and a refusal means that nothing runs.
  else await turns.stop(steerKey).catch(() => {});
}

/** The chat of an open approval, question or subagent; null when it is not one of the engine. */
export const engineChatOf = turns.chatOf;

export async function answerEngineApproval(id: string, approved: boolean, { scope, note }: ApprovalChoice): Promise<boolean> {
  try {
    // The caller of `cancel` also stops the turn.
    return await turns.approve(id, approved, scope === "cancel" || !scope ? "once" : scope, note);
  } catch {
    return false;
  }
}

/** Answers a question form. `media` holds the ids of the files of each question. */
export async function answerEngineQuestion(
  requestId: string,
  answers: Record<string, string[]>,
  media: Record<string, string[]>,
): Promise<"sent" | "gone" | "failed"> {
  try {
    const chatId = turns.chatOf(requestId);
    if (!chatId) return "gone";
    const { attachments, uploads } = await answerFiles(chatId, media);
    return await turns.answer(requestId, answers, attachments, uploads);
  } catch {
    return "failed";
  }
}

export const stopEngineSubagent = turns.stopSubagent;

/**
 * The way of a message into the running turn: `other`, or the engine when the turn runs there. The engine takes a
 * message at once, so nothing can come back. `engine` tells that the turn runs there, which `isEngineTurn` learns only
 * when the turn starts. `followUp` gives the request of a message that waits for the end of the turn; null keeps the
 * message in this window.
 */
export function engineSteerChannel(
  steerKey: string,
  other: SteerChannel,
  engine = false,
  followUp?: (item: PendingMessage) => Promise<GeneralistAgentRequest | null>,
): SteerChannel {
  let takesFiles = true;
  let chatId: string | null = null;
  return {
    ...other,
    ...(engine ? { files: () => takesFiles } : {}),
    ...(engine && followUp
      ? {
          queue: async (item, open) => {
            const request = await followUp(item).catch(() => null);
            if (request) chatId = request.conversation_id ?? null;
            return request !== null && queueOnEngine(steerKey, { ...request, steer_key: item.serverId }, open);
          },
          waits: async () => chatId !== null && turns.waits(chatId),
        }
      : {}),
    post: async (message, media = []) => {
      if (!isEngineTurn(steerKey)) return other.post(message);
      const id = crypto.randomUUID();
      const { text, modelParts } = asWritten(message);
      try {
        // The chat's stream can show the message before the call ends.
        if (media.length) steeredMedia.set(id, media);
        if (!(await turns.steer(steerKey, id, text, await engineFiles(media.map((file) => file.id))))) return null;
      } catch (error) {
        if ((error as { code?: string }).code === "unsupported") takesFiles = false;
        if (isLost(error)) throw error;
        return null;
      }
      other.onApplied?.({ ids: [id], text, modelParts, ...(media.length ? { media } : {}) });
      return id;
    },
    withdraw: async (ids) => (isEngineTurn(steerKey) ? { ids: [], delivered: ids } : other.withdraw(ids)),
  };
}
