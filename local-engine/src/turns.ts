/** Send, steer and stop. */
import { storeAttachments } from "./attachments.ts";
import type { Context } from "./context.ts";
import { newCommandId, origin, requirePermissionMode, toModelSelection } from "./ids.ts";
import { hasPlanMode } from "./plan-mode.ts";
import { createQueue } from "./queue.ts";
import { id, ORCHESTRATION, WS_METHODS, type ServerProvider, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type TurnsApi } from "./types.ts";

export function createTurns(context: Context): TurnsApi {
  const { connection, shell } = context;

  /** A side chat has no control for the modes: it always has those of its chat. T3 only copies them at its start. */
  async function sideChatsOf(chatId: string): Promise<readonly T3ThreadShell[]> {
    await shell.ready();
    return [...shell.threads()].filter(({ lineage, archivedAt }) => lineage.sideChat === true && lineage.parentThreadId === chatId && archivedAt === null);
  }

  return {
    ...createQueue(context),

    async send(chatId, input) {
      await shell.ready();
      shell.thread(chatId);
      const attachments = await storeAttachments(connection, chatId, input.messageId, input.attachments ?? []);
      // Read after the uploads: the running turn can end while they run.
      const { activeRunId } = shell.thread(chatId);
      const delivery = input.delivery ?? "queue";
      await connection.command({
        type: "message.dispatch",
        ...origin,
        // The same message id gives the same command id, so a repeated send is stored once.
        commandId: id(`skynet:send:${chatId}:${input.messageId}`),
        threadId: id(chatId),
        messageId: id(input.messageId),
        text: input.text,
        attachments,
        ...(delivery === "queue" ? {} : { deliveryIntent: delivery }),
        dispatchMode:
          activeRunId === null
            ? { type: "start_immediately" }
            : delivery === "queue"
              ? { type: "queue_after_active" }
              : { type: delivery === "steer" ? "steer_active" : "restart_active", targetRunId: activeRunId },
      });
    },

    async stop(chatId) {
      await connection.command({ type: "thread.stop", commandId: newCommandId(), threadId: id(chatId) });
    },

    async stopSubagent(chatId, subagentId) {
      const projection = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
      // The UI knows the id of the tool card. T3 wants the id of the subagent behind it.
      const card = projection.turnItems.find((item) => item.type === "subagent" && item.id === subagentId);
      const wanted = card?.type === "subagent" ? card.subagentId : subagentId;
      const subagent = projection.subagents.find((entry) => entry.id === wanted);
      if (!subagent?.runId) throw new LocalChatError("not_found", "There is no such subagent in this chat.");
      await connection.command({
        type: "subagent.stop",
        commandId: newCommandId(),
        threadId: id(chatId),
        runId: subagent.runId,
        subagentId: subagent.id,
      });
    },

    async resumeQueue(chatId) {
      await connection.command({ type: "queue.resume", commandId: newCommandId(), threadId: id(chatId) });
    },

    async cancelQueued(chatId, turnId) {
      await connection.command({ type: "queued-run.cancel", commandId: newCommandId(), threadId: id(chatId), runId: id(turnId) });
    },

    async editQueued(chatId, turnId, text) {
      await connection.command({ type: "queued-run.edit", commandId: newCommandId(), threadId: id(chatId), runId: id(turnId), text });
    },

    async setModel(chatId, model) {
      await shell.ready();
      const modelSelection = toModelSelection(model);
      const sameAccount = shell.thread(chatId).modelSelection.instanceId === modelSelection.instanceId;
      await connection.command({
        type: sameAccount ? "thread.model-selection.set" : "provider.switch",
        commandId: newCommandId(),
        threadId: id(chatId),
        modelSelection,
      });
    },

    async setPermissionMode(chatId, mode) {
      const runtimeMode = requirePermissionMode(mode);
      await connection.command({ type: "thread.runtime-mode.set", commandId: newCommandId(), threadId: id(chatId), runtimeMode });
      for (const { id: threadId } of await sideChatsOf(chatId)) {
        await connection.command({ type: "thread.runtime-mode.set", commandId: newCommandId(), threadId, runtimeMode });
      }
    },

    async setInteractionMode(chatId, mode) {
      const sideChats = await sideChatsOf(chatId);
      let providers: readonly ServerProvider[] = [];
      if (mode === "plan") {
        const account = shell.thread(chatId).modelSelection.instanceId;
        ({ providers } = await connection.call(WS_METHODS.serverGetConfig, {}));
        // T3 stores the mode for every CLI. A CLI without plan mode would then edit files or fail the turn.
        const provider = providers.find((entry) => entry.instanceId === account);
        if (provider && hasPlanMode(provider) === false) {
          throw new LocalChatError("unsupported", `The CLI of account ${account} has no plan mode.`);
        }
      }
      await connection.command({ type: "thread.interaction-mode.set", commandId: newCommandId(), threadId: id(chatId), interactionMode: mode });
      for (const { id: threadId, modelSelection } of sideChats) {
        const provider = providers.find((entry) => entry.instanceId === modelSelection.instanceId);
        if (provider && hasPlanMode(provider) === false) continue;
        await connection.command({ type: "thread.interaction-mode.set", commandId: newCommandId(), threadId, interactionMode: mode });
      }
    },
  };
}
