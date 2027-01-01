/** Checkpoints, diffs and rewind. T3 takes a Git checkpoint of the whole folder before the first turn and after each turn. */
import { existsSync } from "node:fs";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { withoutPrivateLines } from "./private-files.ts";
import { usableCheckpoints } from "./snapshot.ts";
import { DateTime, ORCHESTRATION, id, type T3Projection } from "./t3.ts";
import { LocalChatError, type CheckpointsApi, type RewindOptions } from "./types.ts";
import { fingerprint, isInside, realPath, refused, restorePlan, type Refusal } from "./worktree-files.ts";

type Checkpoint = T3Projection["checkpoints"][number];

const REWIND_TIMEOUT_MS = 120_000;
const CAPTURE_TIMEOUT_MS = 30_000;
const POLL_MS = 100;
const LISTED_FILES = 500;
const SETTLED: ReadonlySet<string> = new Set(["completed", "interrupted", "failed", "cancelled"]);
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const turnNumber = (checkpoint: Checkpoint) => checkpoint.appRunOrdinal ?? checkpoint.ordinalWithinScope;

export function createCheckpoints({ connection, shell }: Context): CheckpointsApi {
  const read = async (chatId: string) => {
    await shell.ready();
    shell.thread(chatId);
    return connection.call(ORCHESTRATION.getThreadProjection, {
      threadId: id<never>(chatId),
      fields: ["runs", "checkpoints", "checkpointScopes", "providerThreads", "providerSessions"],
    });
  };

  /** T3 ends a turn before it takes the checkpoint. Without it, the turn's own edits look like edits of the user. */
  const readCaptured = async (chatId: string) => {
    for (;;) {
      const projection = await read(chatId);
      const last = projection.runs.findLast((entry) => SETTLED.has(entry.status) && entry.startedAt !== null);
      const waiting =
        last?.completedAt &&
        !projection.checkpoints.some((checkpoint) => checkpoint.runId === last.id) &&
        Date.now() < DateTime.toEpochMillis(last.completedAt) + CAPTURE_TIMEOUT_MS;
      if (!waiting) return projection;
      await sleep(POLL_MS);
    }
  };

  /** T3 refuses with the same rules, but only after the user asked. These reasons let the UI say it first. */
  function conversationReason(projection: T3Projection, checkpoint: Checkpoint): Refusal | null {
    const { thread } = projection;
    if (thread.archivedAt !== null) return { reason: "archived", message: "The chat is archived. Restore it first." };
    if (projection.runs.some((entry) => !SETTLED.has(entry.status) && entry.status !== "rolled_back")) {
      return { reason: "running", message: "The chat has a running or queued turn. Stop it first." };
    }
    if (!lastTurnAfter(projection, checkpoint)) return { reason: "nothing_after", message: "Nothing happened in the chat after this point." };
    const provider = projection.providerThreads.find((entry) => entry.id === thread.activeProviderThreadId);
    const session = projection.providerSessions.find((entry) => entry.id === provider?.providerSessionId);
    if (!session) return { reason: "no_session", message: "The CLI has no session to rewind." };
    const { threads, checkpointing, context } = session.capabilities;
    if (
      !threads.canRollbackThread ||
      !checkpointing.providerRollbackReturnsSnapshot ||
      !(checkpointing.providerCanRollbackConversation || context.canConsumeHandoffSummaries)
    ) {
      return { reason: "cli_unsupported", message: `T3 cannot rewind a ${session.driver} chat.` };
    }
    return null;
  }

  function filesReason(projection: T3Projection, checkpoint: Checkpoint): Refusal | null {
    const { worktreePath, id: chatId } = projection.thread;
    if (worktreePath === null) return { reason: "project_folder", message: "The chat works in the project folder. T3 restores files only in a worktree of its own." };
    if (checkpoint.status !== "ready" || checkpoint.conversationOnly) return { reason: "no_file_checkpoint", message: "T3 has no file checkpoint for this point." };
    const scope = projection.checkpointScopes.find((entry) => entry.id === checkpoint.scopeId);
    if (!scope || realPath(scope.cwd) !== realPath(worktreePath)) return { reason: "other_folder", message: "The checkpoint belongs to another folder." };
    const other = shell.summaries().find((chat) => {
      const { lineage } = shell.thread(chat.id);
      // T3 allows some stopped subagents and side chats, so it decides for those.
      if (chat.id === chatId || lineage.relationshipToParent === "subagent" || lineage.sideChat) return false;
      const folder = chat.worktreePath ?? chat.folder;
      return isInside(folder, worktreePath) || isInside(worktreePath, folder);
    });
    return other ? { reason: "in_use", message: `The chat "${other.title}" uses the same folder, so its files could be lost.` } : null;
  }

  function inspect(projection: T3Projection, checkpointId: string) {
    const checkpoint = usableCheckpoints(projection).find((entry) => entry.id === checkpointId);
    if (!checkpoint) throw new LocalChatError("not_found", "This checkpoint does not exist any more.");
    const conversation = conversationReason(projection, checkpoint);
    return { checkpoint, conversation, files: conversation ?? filesReason(projection, checkpoint) };
  }

  /** What a restore does to the files now. T3 itself reports nothing of this, and it keeps no copy. */
  async function look(projection: T3Projection, checkpoint: Checkpoint) {
    const worktree = projection.thread.worktreePath!;
    // A new turn makes the look old, also when it changed no file.
    const point = [checkpoint.id, lastTurnAfter(projection, checkpoint)!.id];
    if (!existsSync(worktree)) return { files: [], otherEdits: [], fingerprint: fingerprint(worktree, [], point) };
    const newest = usableCheckpoints(projection)
      .filter((entry) => entry.status === "ready" && !entry.conversationOnly)
      .reduce((best, entry) => (turnNumber(best) > turnNumber(entry) ? best : entry), checkpoint);
    try {
      const plan = await restorePlan(worktree, checkpoint.ref);
      const uncovered = projection.checkpointScopes.find(
        (scope) => scope.repositoryPath !== undefined && !plan.folders.some((folder) => realPath(folder) === realPath(scope.cwd)),
      );
      if (uncovered) throw refused({ reason: "other_repositories", message: `T3 would also restore the repository ${uncovered.cwd}. Its changes cannot be listed first.` });
      const later = await restorePlan(worktree, newest.ref);
      return { files: plan.files, otherEdits: later.files.map((file) => file.path), fingerprint: fingerprint(worktree, plan.files, point) };
    } catch (cause) {
      if (cause instanceof LocalChatError) throw cause;
      throw refused({ reason: "check_failed", message: "Could not check which files the rewind changes, so the files stay as they are." }, cause);
    }
  }

  return {
    async list(chatId) {
      return usableCheckpoints(await readCaptured(chatId)).map((checkpoint) => ({
        id: checkpoint.id,
        scopeId: checkpoint.scopeId,
        turnId: checkpoint.runId,
        turnNumber: turnNumber(checkpoint),
        ready: checkpoint.status === "ready",
        files: checkpoint.files.map(({ path, kind, additions, deletions }) => ({ path, kind, additions, deletions })),
      }));
    },

    async diff(chatId, fromTurnNumber, toTurnNumber) {
      // T3 hides changes of spaces only, unless it is told not to.
      const { diff, repositories } = await connection.call(ORCHESTRATION.getTurnDiff, {
        threadId: id<never>(chatId),
        fromTurnCount: fromTurnNumber,
        toTurnCount: toTurnNumber,
        ignoreWhitespace: false,
      });
      return withoutPrivateLines([diff, ...(repositories ?? []).map((repository) => repository.diff)].filter(Boolean).join("\n"));
    },

    async rewindOptions(chatId, checkpointId): Promise<RewindOptions> {
      const projection = await readCaptured(chatId);
      const { checkpoint, conversation, files } = inspect(projection, checkpointId);
      const answer = (refusal: Refusal | null) => ({
        conversation: conversation === null,
        files: refusal === null,
        reason: refusal?.message ?? null,
        reasonCode: refusal?.reason ?? null,
      });
      if (files) return { ...answer(files), otherEdits: [], changes: null };
      try {
        const now = await look(projection, checkpoint);
        const changes = { files: now.files.slice(0, LISTED_FILES), total: now.files.length, fingerprint: now.fingerprint };
        return { ...answer(null), otherEdits: now.otherEdits, changes };
      } catch (error) {
        const { reason, message } = error as LocalChatError & Refusal;
        return { ...answer({ reason, message }), otherEdits: [], changes: null };
      }
    },

    async rewind(chatId, { checkpointId, restoreFiles, fingerprint: seen, discardOtherEdits }) {
      // T3 restores files when the field is missing.
      if (typeof restoreFiles !== "boolean") throw new LocalChatError("invalid", "Say if the rewind restores files.");
      if (restoreFiles && !seen) throw new LocalChatError("invalid", "A rewind with files needs the fingerprint of rewindOptions.");
      const projection = await readCaptured(chatId);
      const { checkpoint, conversation, files } = inspect(projection, checkpointId);
      const refusal = restoreFiles ? files : conversation;
      if (refusal) throw refused(refusal);
      if (restoreFiles) {
        const now = await look(projection, checkpoint);
        if (now.fingerprint !== seen) {
          throw refused({ reason: "changed_since_check", message: "The files or the chat changed after the last look. Look at the list again." });
        }
        if (now.otherEdits.length > 0 && !discardOtherEdits) {
          const more = now.otherEdits.length > 5 ? ` and ${now.otherEdits.length - 5} more` : "";
          throw refused({ reason: "other_edits", message: `The rewind would delete changes made outside the chat: ${now.otherEdits.slice(0, 5).join(", ")}${more}.` });
        }
      }

      const last = lastTurnAfter(projection, checkpoint)!;
      const commandId = newCommandId();
      await connection.command({
        type: "checkpoint.rollback",
        commandId,
        threadId: id<never>(chatId),
        scopeId: checkpoint.scopeId,
        checkpointId: checkpoint.id,
        restoreFiles,
      });
      // T3 only stored the request. The turns change to `rolled_back` when the work is done.
      for (const deadline = Date.now() + REWIND_TIMEOUT_MS; Date.now() < deadline; ) {
        const now = await read(chatId).catch((error: LocalChatError) => {
          if (error.code === "disconnected") return undefined;
          throw error;
        });
        const { rollbackFailure, rollbackUnrestored } = now?.thread ?? {};
        if (rollbackFailure?.requestId === commandId) throw refused({ reason: "t3_refused", message: rollbackFailure.message });
        if (now?.runs.some((entry) => entry.id === last.id && entry.status === "rolled_back")) {
          if (rollbackUnrestored?.requestId === commandId) {
            throw refused({ reason: "unrestored", message: `The chat went back, but T3 could not restore the files in: ${rollbackUnrestored.repositories.join(", ")}.` });
          }
          return;
        }
        await sleep(POLL_MS);
      }
      throw new LocalChatError("disconnected", "T3 did not confirm the rewind in time.");
    },
  };
}

function lastTurnAfter(projection: T3Projection, checkpoint: Checkpoint) {
  return projection.runs.findLast((entry) => SETTLED.has(entry.status) && entry.ordinal > turnNumber(checkpoint));
}
