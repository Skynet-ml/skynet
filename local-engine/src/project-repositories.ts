/** The repositories that a project tracks beside its own folder, and the ones that a worktree chat holds. Nothing here deletes a file. */
import { isAbsolute } from "node:path";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { projectFor } from "./project.ts";
import { id, WS_METHODS, type RpcInput } from "./t3.ts";
import { LocalChatError, type ProjectsApi } from "./types.ts";

type AddInput = RpcInput<typeof WS_METHODS.workspaceAddTaskFolderRepository>;
type RepositoriesApi = Pick<ProjectsApi, "repositories" | "suggestedRepositories" | "addRepository" | "removeRepository" | "addableToWorktree" | "addToWorktree">;

const invalid = (message: string) => new LocalChatError("invalid", message);

export function createProjectRepositories(context: Context): RepositoriesApi {
  const { connection, shell } = context;

  const tracked = async (projectId: string) => (await connection.call(WS_METHODS.workspaceListFolders, { projectId: id(projectId) })).folders;

  /** A folder that no chat used yet has no project, and so no tracked folder. A read does not make one. */
  async function repositories(folder: string) {
    await shell.ready();
    const project = shell.projectIdForFolder(folder.replace(/(?<=.)\/+$/, ""));
    if (project === undefined) return [];
    return (await tracked(project)).map(({ name, path, state, discovered, hasCommits }) => ({ name, path, state, found: discovered === true, hasCommits: hasCommits !== false }));
  }

  /** The folder of a chat whose worktree has room for more repositories, or null. */
  async function taskFolder(chatId: string) {
    await shell.ready();
    const { worktreePath, projectId } = shell.thread(chatId);
    if (worktreePath === null) return null;
    const { taskFolder: task } = await connection.call(WS_METHODS.workspaceTaskFolder, { worktreePath: id(worktreePath) });
    return task && { task, projectId };
  }

  async function addable(chatId: string) {
    const found = await taskFolder(chatId);
    if (!found) return [];
    const present = new Set<string>([found.task.projectRoot, ...found.task.repositories.map((repository) => repository.repositoryPath)]);
    return (await tracked(found.projectId)).filter((folder) => folder.state === "git" && !present.has(folder.path)).map(({ name, path }) => ({ name, path }));
  }

  return {
    repositories,

    async suggestedRepositories(folder) {
      const [{ folders }, present] = await Promise.all([connection.call(WS_METHODS.workspaceScanFolders, { workspaceRoot: id(folder) }), repositories(folder)]);
      const paths = new Set(present.map((entry) => entry.path));
      // T3 tracks the repositories below the project itself, so only the ones of a workspace file are left to offer.
      return folders.filter((entry) => entry.source === "code-workspace" && !paths.has(entry.path)).map(({ name, path }) => ({ name, path }));
    },

    async addRepository(folder, path) {
      if (typeof path !== "string" || !isAbsolute(path)) throw invalid("The repository is not a full path.");
      const clean = path.replace(/(?<=.)\/+$/, "");
      const projectId = await projectFor(context, folder);
      await connection.call(WS_METHODS.projectsMutate, {
        type: "project.update",
        commandId: newCommandId(),
        projectId: id(projectId),
        trackFolders: [{ path: id(clean), name: id((clean.split("/").at(-1) || clean).slice(0, 128)) }],
      });
      return repositories(folder);
    },

    async removeRepository(folder, path) {
      const projectId = await projectFor(context, folder);
      await connection.call(WS_METHODS.projectsMutate, { type: "project.update", commandId: newCommandId(), projectId: id(projectId), untrackFolders: [id(path)] });
      return repositories(folder);
    },

    addableToWorktree: addable,

    async addToWorktree(chatId, path) {
      if (!(await addable(chatId)).some((entry) => entry.path === path)) throw invalid("The project does not track this repository, or the chat has it already.");
      await connection.call(WS_METHODS.workspaceAddTaskFolderRepository, { threadId: id<AddInput["threadId"]>(chatId), repositoryPath: id(path) });
    },
  };
}
