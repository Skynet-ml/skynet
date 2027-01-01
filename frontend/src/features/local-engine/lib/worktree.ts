/** The worktree of an engine chat, for the question before a chat is deleted. */
import { knownEngineChat } from "./chats";
import { engineCall } from "./client";

export interface EngineWorktree {
  folder: string;
  path: string;
  branch: string | null;
  onlyChat: boolean;
  dirty: boolean;
}

/** Reads the chat's own worktree; null when the chat works in the project folder. */
export async function engineWorktree(chatId: string): Promise<EngineWorktree | null> {
  const chat = knownEngineChat(chatId);
  if (!chat?.worktreePath) return null;
  const info = await engineCall<{ dirty: boolean; chats: ReadonlyArray<{ id: string }> }>(
    "worktrees",
    "info",
    chat.worktreePath,
  );
  return {
    folder: chat.folder,
    path: chat.worktreePath,
    branch: chat.branch,
    onlyChat: info.chats.every((each) => each.id === chatId),
    dirty: info.dirty,
  };
}

/** Removes a worktree. The engine refuses while a chat uses it, so delete the chat first. */
export function removeEngineWorktree({ folder, path }: EngineWorktree, force: boolean): Promise<void> {
  return engineCall("worktrees", "remove", { folder, path, force });
}
