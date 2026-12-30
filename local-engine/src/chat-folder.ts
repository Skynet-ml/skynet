/** The folder that a chat works in: its worktree, or the project folder. */
import { join } from "node:path";
import type { Context } from "./context.ts";
import { LocalChatError } from "./types.ts";
import { repositoriesBelow } from "./worktree-files.ts";

export async function chatFolder({ shell }: Context, chatId: string): Promise<string> {
  await shell.ready();
  const { worktreePath, projectId } = shell.thread(chatId);
  return worktreePath ?? shell.folderPath(projectId);
}

/** The folder of one repository of the chat. `repository` is a path that `changes.repositories` gives, or empty for the chat's own folder. */
export async function repositoryFolder(context: Context, chatId: string, repository = ""): Promise<string> {
  const cwd = await chatFolder(context, chatId);
  if (!repository) return cwd;
  if (!(await repositoriesBelow(cwd)).some(({ path }) => path === repository)) throw new LocalChatError("not_found", "This repository is not in the folder of the chat.");
  return join(cwd, repository);
}
