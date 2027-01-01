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

const isDisconnected = (error: unknown): boolean => error instanceof LocalChatError && error.code === "disconnected";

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
  async function sendMode(chatId: string, mode: PermissionMode): Promise<{ readonly sequence: number }> {
    const commandId = newCommandId();
    unconfirmed.set(chatId, { commandId, mode });
    try {
      return await connection.command({ type: "thread.runtime-mode.set", commandId, threadId: id(chatId), runtimeMode: mode });
    } catch (error) {
      if (!isDisconnected(error) && unconfirmed.get(chatId)?.commandId === commandId) unconfirmed.delete(chatId);
      throw error;
    }
  }

  /**
   * Ends the wait for an unconfirmed change, and returns its sequence, or undefined without one. T3's events do not tell
   * who sent a command. But T3 takes a command id one time, and answers a second command with the sequence of the first
   * one (Orchestrator.ts `replayCommandReceipt`). `mode` counts only if the first command never arrived.
   */
  async function confirmLate(chatId: string, mode: PermissionMode): Promise<number | undefined> {
    const late = unconfirmed.get(chatId);
    if (!late) return undefined;
    try {
      const { commandId: lateId } = late;
      const answer = await connection.command({ type: "thread.runtime-mode.set", commandId: lateId, threadId: id(chatId), runtimeMode: mode });
      return answer.sequence;
    } catch (error) {
      if (isDisconnected(error)) throw error;
      // T3 refused the first command, so it changed nothing.
      return undefined;
    }
  }

  /**
   * Sets the mode, and returns the newest one that another client set after the caller saw `expected`, or null. T3 has
   * no change that depends on the mode of before, but the events of a chat keep their order and never leave a mode out.
   * So they also show a change of a phone just before this one. `sent.maybe` tells whether T3 can have a change.
   */
  async function replaceMode(chatId: string, mode: PermissionMode, expected: PermissionMode, sent: { maybe: boolean }): Promise<PermissionMode | null> {
    let stop = () => {};
    let timer: NodeJS.Timeout | undefined;
    let over = false;
    try {
      const picked = await new Promise<PermissionMode | null>((resolve, reject) => {
        timer = setTimeout(() => reject(new LocalChatError("disconnected", "The T3 server did not confirm the change in time.")), REPLACE_TIMEOUT_MS);
        let before: PermissionMode | null = null;
        let late: number | undefined;
        let own: number | undefined;
        const modes: Array<{ readonly sequence: number; readonly mode: PermissionMode }> = [];
        /** A change can have more events, and T3 answers with the sequence of its last one. So its mode is the last one until there. */
        const drop = (last: number) => {
          const index = modes.findLastIndex(({ sequence }) => sequence <= last);
          if (index >= 0) modes.splice(index, 1);
        };
        stop = connection.subscribe(
          ORCHESTRATION.subscribeThread,
          () => ({ threadId: id<never>(chatId), acceptBoundedSnapshot: true }),
          async (item) => {
            if (item.kind === "snapshot") {
              // A lost connection: the new snapshot does not tell which modes came before the change.
              if (own !== undefined) return reject(new LocalChatError("disconnected", "The connection ended during a change of the permission mode."));
              const { runtimeMode } = item.projection.thread;
              const open = unconfirmed.get(chatId);
              const sentBefore = sent.maybe;
              sent.maybe = true;
              try {
                // The mode of now, so a late change that never arrived changes nothing.
                late = await confirmLate(chatId, runtimeMode);
                // After the time limit the caller knows of no change, so none may follow.
                if (over) return;
                // The next item waits for this answer.
                own = (await sendMode(chatId, mode)).sequence;
              } catch (error) {
                // T3 refused it, so it changed nothing. Only a late change can still have done so.
                if (!open && !isDisconnected(error)) sent.maybe = sentBefore;
                return reject(error);
              }
              const isLate = late !== undefined && late <= item.snapshotSequence && runtimeMode === open?.mode;
              if (runtimeMode !== expected && !isLate) before = runtimeMode;
            } else if (item.kind === "event" && own !== undefined) {
              if (item.event.type === "thread.runtime-mode-updated" && item.sequence <= own) {
                modes.push({ sequence: item.sequence, mode: item.event.payload.runtimeMode });
              }
              if (item.sequence < own) return;
              drop(own);
              if (late !== undefined) drop(late);
              resolve(modes.at(-1)?.mode ?? before);
            }
          },
          reject,
        );
      });
      unconfirmed.delete(chatId);
      return picked;
    } finally {
      over = true;
      clearTimeout(timer);
      stop();
    }
  }

  /** The caller reads the mode from the list next, and an old one there would become the chat's own mode. */
  const untilShown = (chatId: string, mode: PermissionMode) => shell.until(() => (shell.thread(chatId).runtimeMode === mode ? true : undefined));

  /**
   * Sets the mode, puts a stricter one of another client back, and returns the newest mode of another client, or null.
   * An error is `disconnected` without a reason only when nobody knows the mode of the chat and the picks before it.
   */
  async function changeMode(chatId: string, mode: PermissionMode, expected: PermissionMode): Promise<PermissionMode | null> {
    const sent = { maybe: false };
    try {
      let now = mode;
      let picked = await replaceMode(chatId, now, expected, sent);
      let newest = picked;
      // Another client can also set a mode while this one puts a stricter one back.
      while (picked !== null && isStricter(picked, now)) {
        const shown = now;
        now = picked;
        picked = await replaceMode(chatId, now, shown, sent);
        newest = picked ?? newest;
      }
      await untilShown(chatId, now);
      return newest;
    } catch (error) {
      if (sent.maybe) throw new LocalChatError("disconnected", "The T3 server did not confirm the permission mode.", { cause: error });
      if (isDisconnected(error)) throw new LocalChatError("disconnected", "The T3 server did not get the permission mode.", { cause: error, reason: "not_sent" });
      throw error;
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

    async setPermissionMode(chatId, mode, onlyThisChat, expected) {
      const runtimeMode = requirePermissionMode(mode);
      let newest: PermissionMode | null = null;
      if (expected === undefined) {
        // A late change must not replace this pick.
        await confirmLate(chatId, runtimeMode);
        await sendMode(chatId, runtimeMode);
        unconfirmed.delete(chatId);
        await untilShown(chatId, runtimeMode);
      } else {
        newest = await changeMode(chatId, runtimeMode, expected);
      }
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
