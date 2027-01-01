/** Send, steer and stop. */
import { randomUUID } from "node:crypto";
import { storeAttachments } from "./attachments.ts";
import type { Context } from "./context.ts";
import { iso } from "./engine-http.ts";
import { isStricter, newCommandId, origin, requirePermissionMode, toModelSelection } from "./ids.ts";
import { hasPlanMode } from "./plan-mode.ts";
import { createQueue } from "./queue.ts";
import {
  canDetachThreadProviderSession,
  canResumeThread,
  deriveResumableRunId,
  deriveThreadRuntime,
  id,
  ORCHESTRATION,
  workspacePreparationRetryRunIds,
  WS_METHODS,
  type ServerProvider,
  type T3Projection,
  type T3ThreadShell,
} from "./t3.ts";
import { LocalChatError, type PermissionMode, type StopState, type TurnsApi } from "./types.ts";

/** As the wait for T3's list (`shell.until`). A lost connection or a silent server must not hold the start of a turn. */
const REPLACE_TIMEOUT_MS = 10_000;

export function createTurns(context: Context): TurnsApi {
  const { connection, shell } = context;

  /** A side chat has no control for the modes: it always has those of its chat. T3 only copies them at its start. */
  async function sideChatsOf(chatId: string): Promise<readonly T3ThreadShell[]> {
    await shell.ready();
    return [...shell.threads()].filter(({ lineage, archivedAt }) => lineage.sideChat === true && lineage.parentThreadId === chatId && archivedAt === null);
  }

  const read = (chatId: string): Promise<T3Projection> => connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });

  const queueHeld = ({ runs }: T3Projection): boolean => runs.some((run) => run.status === "queued" && run.queueHeld === true);

  /** As T3's `stopThreadSession` (client-runtime `operations/commands.ts`). */
  async function disconnect(chatId: string): Promise<void> {
    const { providerSessions } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId), fields: ["providerSessions"] });
    for (const session of providerSessions) {
      await connection.command({
        type: "provider-session.detach",
        commandId: newCommandId(),
        threadId: id(chatId),
        providerSessionId: session.id,
        reason: "client-requested",
      });
    }
  }

  /** The last change of a mode in a chat that got no answer. T3 can still take it, or took it already. */
  const unconfirmed = new Map<string, { readonly commandId: ReturnType<typeof newCommandId>; readonly mode: PermissionMode }>();

  /** The caller deletes the chat from `unconfirmed` when it knows that T3 took the mode. */
  async function sendMode(chatId: string, mode: PermissionMode, commandId = newCommandId()): Promise<{ readonly sequence: number }> {
    unconfirmed.set(chatId, { commandId, mode });
    try {
      return await connection.command({ type: "thread.runtime-mode.set", commandId, threadId: id(chatId), runtimeMode: mode });
    } catch (error) {
      const refused = !(error instanceof LocalChatError && error.code === "disconnected");
      if (refused && unconfirmed.get(chatId)?.commandId === commandId) unconfirmed.delete(chatId);
      throw error;
    }
  }

  /**
   * Ends the wait for an unconfirmed change, and returns its sequence, or undefined without one. T3's events do not tell
   * who sent a command. But T3 takes a command id one time, and answers a second command with the sequence of the first
   * one (Orchestrator.ts `replayCommandReceipt`). `mode` counts only if the first command never arrived.
   */
  async function confirmLate(chatId: string, mode: PermissionMode, commandId?: string): Promise<number | undefined> {
    const late = unconfirmed.get(chatId);
    if (!late || late.commandId === commandId) return undefined;
    try {
      const { commandId: lateId } = late;
      const answer = await connection.command({ type: "thread.runtime-mode.set", commandId: lateId, threadId: id(chatId), runtimeMode: mode });
      return answer.sequence;
    } catch (error) {
      if (error instanceof LocalChatError && error.code === "disconnected") throw error;
      // T3 refused the first command, so it changed nothing.
      return undefined;
    }
  }

  /**
   * Sets the mode. `picked` is the newest one that another client set after the caller saw `expected`, or null, and
   * `now` is the mode of the chat then. T3 has no change that depends on the mode of before, but the events of a chat
   * keep their order and never leave a mode out. So they also show a change of a phone just before this one. With the
   * `commandId` of a change that T3 took already, nothing changes, and a mode that came after it is the pick.
   */
  async function replaceMode(
    chatId: string,
    mode: PermissionMode,
    expected: PermissionMode,
    commandId?: ReturnType<typeof newCommandId>,
  ): Promise<{ readonly picked: PermissionMode | null; readonly now: PermissionMode }> {
    let stop = () => {};
    let timer: NodeJS.Timeout | undefined;
    let over = false;
    try {
      const replaced = await new Promise<{ picked: PermissionMode | null; now: PermissionMode }>((resolve, reject) => {
        timer = setTimeout(() => reject(new LocalChatError("disconnected", "The T3 server did not confirm the change in time.")), REPLACE_TIMEOUT_MS);
        let picked: PermissionMode | null = null;
        let now = mode;
        let late: number | undefined;
        let own: number | undefined;
        let last: number | undefined;
        stop = connection.subscribe(
          ORCHESTRATION.subscribeThread,
          () => ({ threadId: id<never>(chatId), acceptBoundedSnapshot: true }),
          async (item) => {
            if (item.kind === "snapshot") {
              // A lost connection: the new snapshot does not tell which modes came before the change.
              if (own !== undefined) return reject(new LocalChatError("disconnected", "The connection ended during a change of the permission mode."));
              const { runtimeMode } = item.projection.thread;
              const before = unconfirmed.get(chatId);
              try {
                // The mode of now, so a late change that never arrived changes nothing.
                late = await confirmLate(chatId, runtimeMode, commandId);
                // After the time limit the caller knows of no change, so none may follow.
                if (over) return;
                // The next item waits for this answer.
                own = (await sendMode(chatId, mode, commandId)).sequence;
              } catch (error) {
                return reject(error);
              }
              if (own <= item.snapshotSequence) {
                // T3 took this change before. A change after it, also one without an answer, holds a newer pick.
                picked = runtimeMode !== mode ? runtimeMode : before && before.commandId !== commandId ? before.mode : null;
                now = runtimeMode;
              } else if (runtimeMode !== expected) {
                const isLate = late !== undefined && late <= item.snapshotSequence && runtimeMode === before?.mode;
                if (!isLate) picked = runtimeMode;
              }
              last = Math.max(own, late ?? 0);
              if (last <= item.snapshotSequence) resolve({ picked, now });
            } else if (item.kind === "event" && last !== undefined) {
              if (item.event.type === "thread.runtime-mode-updated" && item.sequence <= last) {
                now = item.event.payload.runtimeMode;
                if (item.sequence !== own && item.sequence !== late) picked = now;
              }
              if (item.sequence >= last) resolve({ picked, now });
            }
          },
          reject,
        );
      });
      unconfirmed.delete(chatId);
      return replaced;
    } finally {
      over = true;
      clearTimeout(timer);
      stop();
    }
  }

  return {
    ...createQueue(context),
    disconnect,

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
      // The CLI's own workflow has no turn to stop. T3 stops it by another request.
      if (subagent?.workflow) return void (await connection.call(ORCHESTRATION.stopWorkflow, { threadId: id<never>(chatId), subagentId: subagent.id }));
      const child = subagent?.origin === "app_owned" ? subagent.childThreadId : null;
      if (!subagent || (!subagent.runId && child === null)) throw new LocalChatError("not_found", "There is no such subagent in this chat.");
      if (child !== null) {
        // As T3: the parent ends a task that lost its turn, and the agent's own chat ends the turn.
        if (subagent.runId) {
          await connection
            .command({ type: "subagent.stop", commandId: newCommandId(), threadId: id(chatId), runId: subagent.runId, subagentId: subagent.id })
            .catch(() => {});
        }
        return void (await connection.command({ type: "thread.stop", commandId: newCommandId(), threadId: child }));
      }
      if (!subagent.runId) return;
      await connection.command({
        type: "subagent.stop",
        commandId: newCommandId(),
        threadId: id(chatId),
        runId: subagent.runId,
        subagentId: subagent.id,
      });
    },

    async resumeQueue(chatId, turnId) {
      const command = { commandId: newCommandId(), threadId: id<never>(chatId) };
      await connection.command(turnId === undefined ? { type: "queue.resume", ...command } : { type: "queued-run.start", ...command, runId: id(turnId) });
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

    async setPermissionMode(chatId, mode, onlyThisChat, expected, changeId) {
      const runtimeMode = requirePermissionMode(mode);
      let now = runtimeMode;
      let newest: PermissionMode | null = null;
      if (expected === undefined) {
        // A late change must not replace this pick.
        await confirmLate(chatId, runtimeMode);
        await sendMode(chatId, runtimeMode);
        unconfirmed.delete(chatId);
      } else {
        let replaced = await replaceMode(chatId, runtimeMode, expected, changeId === undefined ? undefined : id<never>(`skynet:${changeId}`));
        newest = replaced.picked;
        // Another client can also set a mode while this one puts a stricter one back.
        while (replaced.picked !== null && isStricter(replaced.picked, replaced.now)) {
          replaced = await replaceMode(chatId, replaced.picked, replaced.now);
          newest = replaced.picked ?? newest;
        }
        now = replaced.now;
      }
      // The caller reads the mode from the list next, and an old one there would become the chat's own mode.
      await shell.until(() => (shell.thread(chatId).runtimeMode === now ? true : undefined));
      if (onlyThisChat) return newest;
      for (const { id: threadId } of await sideChatsOf(chatId)) {
        await connection.command({ type: "thread.runtime-mode.set", commandId: newCommandId(), threadId, runtimeMode });
      }
      return newest;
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
    ...createForceStop(context),

    async recovery(chatId) {
      const projection = await read(chatId);
      const turnId = deriveResumableRunId(projection, deriveThreadRuntime(projection));
      const retryable = workspacePreparationRetryRunIds(projection.runs, projection.turnItems);
      return {
        resumable: turnId !== null && canResumeThread(projection, turnId, false),
        retryTurnId: projection.runs.filter((run) => retryable.has(run.id)).toSorted((a, b) => b.ordinal - a.ordinal)[0]?.id ?? null,
        queueHeld: queueHeld(projection),
        connected: canDetachThreadProviderSession(projection),
      };
    },

    async resume(chatId) {
      const projection = await read(chatId);
      const turnId = deriveResumableRunId(projection, deriveThreadRuntime(projection));
      if (turnId !== null) {
        await connection.command({
          type: "message.dispatch",
          ...origin,
          commandId: newCommandId(),
          threadId: id(chatId),
          messageId: id(randomUUID()),
          manualContinuationOfRunId: turnId,
          // T3 removes this text, and its own clients send it too.
          text: "Continue where you left off.",
          attachments: [],
          dispatchMode: { type: "start_immediately" },
        });
        if (!queueHeld(projection)) return;
      }
      await connection.command({ type: "queue.resume", commandId: newCommandId(), threadId: id(chatId) });
    },

    async retrySetup(chatId, turnId) {
      await connection.command({ type: "prepared-run.retry", commandId: newCommandId(), threadId: id(chatId), runId: id(turnId) });
    },

    async restartSession(chatId) {
      await shell.ready();
      const thread = shell.thread(chatId);
      await disconnect(chatId);
      await connection.call(WS_METHODS.serverRefreshProviders, {
        instanceId: thread.modelSelection.instanceId,
        cwd: thread.worktreePath ?? shell.folderPath(thread.projectId),
        fresh: true,
      });
    },
  };
}

const STOPPABLE = new Set(["preparing", "starting", "running"]);

/** As T3's `presentRunStop` (client-runtime `state/threadExecution.ts`). */
function waitingStop({ runs, turnItems }: Pick<T3Projection, "runs" | "turnItems">): StopState | null {
  const started = runs.filter((run) => run.status !== "queued").toSorted((a, b) => b.ordinal - a.ordinal);
  const active = started.find((run) => STOPPABLE.has(run.status));
  const run = active ?? started[0];
  if (!run) return null;
  const items = turnItems.filter((item) => item.runId === run.id && item.status !== "cancelled");
  if (items.some((item) => item.type === "run_interrupt_result")) return null;
  const request = items.findLast((item) => item.type === "run_interrupt_request");
  if (!request || (!active && request.unresponsiveAt === undefined)) return null;
  return {
    state: request.unresponsiveAt === undefined ? "stopping" : "unresponsive",
    turnId: run.id,
    requestedAt: iso(request.startedAt ?? request.updatedAt),
  };
}

export function createForceStop({ connection }: Pick<Context, "connection">): Pick<TurnsApi, "stopState" | "forceStop"> {
  return {
    async stopState(chatId) {
      return waitingStop(await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) }));
    },

    async forceStop(chatId, turnId) {
      const { outcome, sharedWithThreadIds } = await connection.call(ORCHESTRATION.forceStopThread, { threadId: id<never>(chatId), ...(turnId ? { runId: id<never>(turnId) } : {}) });
      return { outcome, sharedWith: sharedWithThreadIds.length };
    },
  };
}
