/** The folder that a chat works in: its worktree, or the project folder. */
import type { Context } from "./context.ts";

export async function chatFolder({ shell }: Context, chatId: string): Promise<string> {
  await shell.ready();
  const { worktreePath, projectId } = shell.thread(chatId);
  return worktreePath ?? shell.folderPath(projectId);
}
