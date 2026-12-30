/** Where a new engine chat works, and the start of its worktree. */
import * as React from "react";
import type { Workspace } from "../types";
import { engineWatch, type EngineError } from "./client";

/** The parts of Skynet's `ChatWorkspace` that name the work folder. */
export interface FolderChoice {
  readonly envMode?: "local" | "worktree";
  readonly worktreePath?: string;
  readonly worktreeBranch?: string;
  readonly worktreeBase?: string;
  readonly worktreeFromOrigin?: boolean;
}

/** Gives the engine's workspace for the user's choice at the start of a chat. */
export function toEngineWorkspace(choice: FolderChoice): Workspace {
  if (choice.envMode !== "worktree") return { type: "folder" };
  if (choice.worktreePath)
    return {
      type: "existing-worktree",
      path: choice.worktreePath,
      ...(choice.worktreeBranch ? { branch: choice.worktreeBranch } : {}),
    };
  return {
    type: "new-worktree",
    baseRef: choice.worktreeBase ?? "HEAD",
    ...(choice.worktreeFromOrigin ? { fromOrigin: true } : {}),
  };
}

export interface WorktreeSetupState {
  readonly phase: string;
  readonly error: string | null;
}

/** Follows the making of a chat's worktree. Null until the engine tells a state. */
export function useWorktreeProgress(chatId: string | null): WorktreeSetupState | null {
  const [read, setRead] = React.useState<{ chatId: string; state: WorktreeSetupState } | null>(null);
  React.useEffect(() => {
    if (!chatId) return;
    return engineWatch<WorktreeSetupState>(
      "worktrees",
      "watchSetup",
      [chatId],
      (state) => setRead({ chatId, state }),
      (error: EngineError) => {
        // A lost connection opens again by itself; the chat shows any other failure.
        if (error.code !== "disconnected") setRead(null);
      },
    );
  }, [chatId]);
  return read?.chatId === chatId ? read.state : null;
}
