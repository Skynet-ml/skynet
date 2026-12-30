/** Goes back to before a message of an engine chat, with or without the files. */
import type { ChatSnapshot, RewindFile, RewindOptions } from "../types";
import { engineCall, EngineError } from "./client";
import { checkpointBefore } from "./turn-points";

/** What the user must see before files change. */
export interface RewindPlan {
  checkpointId: string;
  /** Null when the files cannot go back. */
  fingerprint: string | null;
  /** The first files that change, out of `total`. */
  files: readonly RewindFile[];
  total: number;
  /** Files with edits that no finished turn made. A rewind with files deletes these edits. */
  otherEdits: readonly string[];
}

export type RewindRefusal = "running" | "unsupported" | "failed";

/** done; done but not all files; look again, because files changed after the last look; refused, nothing changed. */
export type RewindOutcome = "done" | "files_failed" | "look_again" | RewindRefusal;

const refusal = (reason: string | null | undefined): RewindRefusal => {
  if (reason === "running") return "running";
  return reason && ["archived", "nothing_after", "no_session", "cli_unsupported"].includes(reason) ? "unsupported" : "failed";
};

/** Reads what a rewind that keeps the first `keep` user messages would change. */
export async function planRewind(snapshot: ChatSnapshot, keep: number): Promise<RewindPlan | RewindRefusal> {
  if (snapshot.activeTurnId) return "running";
  const checkpointId = checkpointBefore(snapshot, keep);
  if (!checkpointId) return "unsupported";
  const options = await engineCall<RewindOptions>("checkpoints", "rewindOptions", snapshot.chat.id, checkpointId);
  if (!options.conversation) return refusal(options.reasonCode);
  const changes = options.files ? options.changes : null;
  return {
    checkpointId,
    fingerprint: changes?.fingerprint ?? null,
    files: changes?.files ?? [],
    total: changes?.total ?? 0,
    otherEdits: options.otherEdits,
  };
}

/** Runs the plan that the user confirmed. Only a plan that named `otherEdits` may delete them. */
export async function runRewind(chatId: string, plan: RewindPlan, restoreFiles: boolean): Promise<RewindOutcome> {
  try {
    await engineCall("checkpoints", "rewind", chatId, {
      checkpointId: plan.checkpointId,
      restoreFiles,
      ...(restoreFiles
        ? { fingerprint: plan.fingerprint, discardOtherEdits: plan.otherEdits.length > 0 }
        : {}),
    });
    return "done";
  } catch (error) {
    const reason = error instanceof EngineError ? error.reason : null;
    if (reason === "changed_since_check" || reason === "other_edits") return "look_again";
    return reason === "unrestored" ? "files_failed" : refusal(reason);
  }
}
