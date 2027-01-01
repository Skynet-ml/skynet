/** Git worktrees. T3 itself refuses to remove one with changes (without force) or one that a chat uses. */
import { existsSync } from "node:fs";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { WS_METHODS, id, parseT3ProjectFile, resolveNewThreadEnvMode, resolveProjectSettings, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type ChatStatus, type WorktreesApi, type WorktreeSettings } from "./types.ts";
import { git, isInside, realPath, refused } from "./worktree-files.ts";

const WORKING: ReadonlySet<ChatStatus> = new Set(["starting", "running", "waiting", "queued"]);

type Ref = RpcSuccess<typeof WS_METHODS.vcsListRefs>["refs"][number];

const toSettings = (settings: RpcSuccess<typeof WS_METHODS.serverGetSettings>): WorktreeSettings => ({
  directory: settings.worktreesDirectory,
  startFromRemote: settings.newWorktreesStartFromOrigin,
  // T3 has null for "no choice". It then reads the project's t3.json, and takes all submodules without one.
  submodules: settings.worktreeSubmodules,
  envMode: settings.defaultThreadEnvMode,
});

export function createWorktrees({ connection, shell }: Context): WorktreesApi {
  async function readRefs(cwd: string): Promise<Ref[]> {
    const refs: Ref[] = [];
    let cursor: number | null = null;
    do {
      const page: RpcSuccess<typeof WS_METHODS.vcsListRefs> = await connection.call(WS_METHODS.vcsListRefs, {
        cwd,
        ...(cursor === null ? {} : { cursor }),
      });
      refs.push(...page.refs);
      cursor = page.nextCursor;
    } while (cursor !== null);
    return refs;
  }

  async function info(path: string) {
    await shell.ready();
    const chats = shell.summaries().filter((chat) => isInside(chat.worktreePath ?? chat.folder, path));
    // The same check as T3's own before it removes a worktree.
    const status = await git(path, ["status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=none"]).catch((cause) => {
      throw refused({ reason: "not_a_worktree", message: `Git cannot read ${path}.` }, cause);
    });
    return { dirty: status.length > 0, chats: chats.map(({ id, title, archived }) => ({ id, title, archived })) };
  }

  /** T3's own path of a worktree of the project, or undefined. */
  async function findWorktree(folder: string, path: string): Promise<string | undefined> {
    const lines = await git(folder, ["worktree", "list", "--porcelain", "-z"]).catch(() => []);
    return lines.filter((line) => line.startsWith("worktree ")).map((line) => line.slice(9)).find((entry) => realPath(entry) === realPath(path));
  }

  /** T3 says why only in text, and a part of it is Git's own. */
  async function removalReason(folder: string, path: string, force: boolean) {
    if (isInside(folder, path)) return "project_folder";
    if (!(await findWorktree(folder, path))) return "not_a_worktree";
    const { dirty, chats } = await info(path);
    if (chats.length > 0) return "in_use";
    return dirty && !force ? "dirty" : "t3_refused";
  }

  return {
    info,

    async listRefs(folder) {
      return (await readRefs(folder)).map((ref) => ({ name: ref.name, isRemote: ref.isRemote === true, current: ref.current, isDefault: ref.isDefault, worktreePath: ref.worktreePath }));
    },

    async create({ folder, baseRef, branch }) {
      const { worktree } = await connection.call(WS_METHODS.vcsCreateWorktree, {
        cwd: folder,
        refName: id(baseRef),
        ...(branch === undefined ? {} : { newRefName: id(branch) }),
        path: null,
      });
      // T3 answers with the asked ref, also when a commit or a remote branch left the worktree without a branch.
      const current = branch ?? (await readRefs(worktree.path)).find((ref) => ref.current && !ref.isRemote)?.name;
      return { path: worktree.path, branch: current ?? null };
    },

    async remove({ folder, path, force }) {
      try {
        await connection.call(WS_METHODS.vcsRemoveWorktree, { cwd: folder, path, force: force === true });
      } catch (error) {
        if (!(error instanceof LocalChatError) || error.code !== "refused") throw error;
        const reason = await removalReason(folder, path, force === true).catch(() => "t3_refused" as const);
        throw refused({ reason, message: error.message }, error);
      }
    },

    async move(chatId, path) {
      await shell.ready();
      const thread = shell.thread(chatId);
      const folder = shell.folderPath(thread.projectId);
      const home = realPath(path) === realPath(folder);
      if (!home && (!existsSync(path) || !(await findWorktree(folder, path)))) {
        throw refused({ reason: "not_a_worktree", message: `${path} is not a worktree of this project.` });
      }
      const [branch] = await git(path, ["branch", "--show-current"]);
      // Read again after the waits above. T3 itself would move a chat in the middle of a turn.
      const chat = shell.summaries().find((entry) => entry.id === chatId);
      if (!chat || WORKING.has(chat.status)) throw refused({ reason: "running", message: "The chat works now. Stop it first." });
      const worktreePath = home ? null : path;
      await connection.command({
        type: "thread.metadata.update",
        commandId: newCommandId(),
        threadId: id(chatId),
        branch: branch?.trim() ? id(branch.trim()) : null,
        worktreePath: worktreePath && id(worktreePath),
        expectedWorktreePath: thread.worktreePath,
      });
      await shell.until(() => (shell.thread(chatId).worktreePath === worktreePath ? true : undefined));
    },

    async fastCheckout(on) {
      const settings = on === undefined ? await connection.call(WS_METHODS.serverGetSettings, {}) : await connection.call(WS_METHODS.serverUpdateSettings, { patch: { fastWorktreeCheckout: on } });
      return settings.fastWorktreeCheckout;
    },

    async settings() {
      return toSettings(await connection.call(WS_METHODS.serverGetSettings, {}));
    },

    async changeSettings({ directory, startFromRemote, submodules, envMode }) {
      const patch = {
        ...(directory === undefined ? {} : { worktreesDirectory: directory }),
        ...(startFromRemote === undefined ? {} : { newWorktreesStartFromOrigin: startFromRemote }),
        ...(submodules === undefined ? {} : { worktreeSubmodules: submodules }),
        ...(envMode === undefined ? {} : { defaultThreadEnvMode: envMode }),
      };
      return toSettings(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },

    async newChatMode(folder) {
      await shell.ready();
      const projectId = shell.projectIdForFolder(folder);
      const { settings, newProjectsRoot } = await connection.call(WS_METHODS.serverGetConfig, {});
      const project = projectId === undefined ? null : id<never>(projectId);
      // As T3, which reads the file only when neither the user's general choice nor the project's decides.
      const file =
        resolveProjectSettings(settings, project).settings.defaultThreadEnvMode === null
          ? await connection.call(WS_METHODS.projectsReadFile, { cwd: folder, relativePath: "t3.json", allowMissing: true }).catch(() => null)
          : null;
      return resolveNewThreadEnvMode({
        projectSettings: resolveProjectSettings(settings, project, null, file && file.exists !== false && !file.truncated ? parseT3ProjectFile(file.contents) : null),
        workspaceRoot: folder,
        newProjectsRoot,
        projectHasThreads: shell.summaries().some((chat) => isInside(chat.folder, folder)),
      });
    },

    async layoutCommands(folder) {
      await shell.ready();
      const project = shell.projectIdForFolder(folder);
      // T3 knows a project from its first chat on.
      if (project === undefined) return [];
      return (await connection.call(WS_METHODS.workspaceLayoutCommands, { projectId: id(project) })).commands;
    },

    async approveLayoutCommand({ folder, kind, command }) {
      await shell.ready();
      const project = shell.projectIdForFolder(folder);
      if (project === undefined) throw new LocalChatError("not_found", "There is no project in this folder.");
      return (await connection.call(WS_METHODS.workspaceApproveLayoutCommands, { projectId: id(project), approvals: [{ kind, command }] })).commands;
    },

    watchSetup(chatId, onChange, onError) {
      return connection.subscribe(
        WS_METHODS.subscribeWorktreeSetup,
        () => ({ threadId: id<never>(chatId), includeProjectCheck: true }),
        // T3 sends null when it tracks no setup for the chat.
        (setup) => {
          if (!setup) return;
          onChange({
            phase: setup.phase,
            error: setup.error,
            startedAt: setup.startedAt,
            endedAt: setup.endedAt,
            scriptName: setup.setupScript?.name ?? null,
            stages: setup.stages.map(({ id, status, startedAt, endedAt, percent, detail, tail }) => ({
              id, status, startedAt, endedAt, percent, detail, tail,
            })),
          });
        },
        (error) => onError?.(error),
      );
    },

    async cancelSetup(chatId) {
      return (await connection.call(WS_METHODS.worktreeSetupCancel, { threadId: id<never>(chatId) })).cancelled;
    },
  };
}
