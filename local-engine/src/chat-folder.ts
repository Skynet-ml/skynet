/** The folder that a chat works in: its worktree, or the project folder. */
import { join } from "node:path";
import type { Context } from "./context.ts";
import { projectFor } from "./project.ts";
import { WS_METHODS, id, type RpcInput } from "./t3.ts";
import { LocalChatError, type ThreadsApi } from "./types.ts";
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

export function createProjectMove(context: Context): Pick<ThreadsApi, "moveToProject" | "moveToFolder" | "leaveProject"> {
  const { connection, shell } = context;
  type Target = RpcInput<typeof WS_METHODS.threadsMoveWorkspace>["target"];

  /** The next read of the chat already has its new folder. */
  async function move(chatId: string, target: Target): Promise<string> {
    const moved = await connection.call(WS_METHODS.threadsMoveWorkspace, { threadId: id<never>(chatId), target });
    await shell.until(() => {
      const { projectId, worktreePath } = shell.thread(chatId);
      return projectId === moved.projectId && (worktreePath ?? shell.folderPath(projectId)) === moved.cwd ? true : undefined;
    });
    return moved.cwd;
  }

  return {
    async moveToProject(chatId, folder) {
      await shell.ready();
      shell.thread(chatId);
      return move(chatId, { type: "project", projectId: id<never>(await projectFor(context, folder)) });
    },

    async moveToFolder(chatId, folder) {
      await shell.ready();
      shell.thread(chatId);
      return move(chatId, { type: "directory", path: id<never>(folder) });
    },

    async leaveProject(chatId) {
      await shell.ready();
      shell.thread(chatId);
      return move(chatId, { type: "scratch" });
    },
  };
}
