/** Changes of T3's own queue: a waiting message joins the running turn, or gets another place. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { id } from "./t3.ts";
import { LocalChatError, type TurnsApi } from "./types.ts";

export function createQueue({ connection, shell }: Context): Pick<TurnsApi, "promoteQueued" | "reorderQueued"> {
  return {
    async promoteQueued(chatId, turnId) {
      await shell.ready();
      const { activeRunId } = shell.thread(chatId);
      if (activeRunId === null) throw new LocalChatError("refused", "No turn runs in this chat, so the message cannot join one.");
      await connection.command({ type: "queued-message.promote-to-steer", commandId: newCommandId(), threadId: id(chatId), queuedRunId: id(turnId), targetRunId: activeRunId });
    },

    async reorderQueued(chatId, turnId, beforeTurnId) {
      await connection.command({ type: "queued-run.reorder", commandId: newCommandId(), threadId: id(chatId), runId: id(turnId), beforeRunId: beforeTurnId ? id(beforeTurnId) : null });
    },
  };
}
