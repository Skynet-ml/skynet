/** Changes as patches: of turns, of the whole chat, of the working tree, of the branch and of one commit. */
import { join } from "node:path";
import { chatFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { ORCHESTRATION, WS_METHODS, id, type RpcInput } from "./t3.ts";
import { LocalChatError, type ChangesApi } from "./types.ts";
import { git, repositoriesBelow } from "./worktree-files.ts";

/** T3 compares with the merge base of a branch, or with the last commit. It does not name that commit. */
async function oldSide(cwd: string, baseRef: string | null | undefined): Promise<string | null> {
  const args = baseRef ? ["merge-base", baseRef, "HEAD"] : ["rev-parse", "--verify", "HEAD"];
  const [sha] = await git(cwd, args).catch(() => []);
  return sha?.trim() || null;
}

export function createChanges(context: Context): ChangesApi {
  const { connection } = context;
  const repositoryFolder = async (chatId: string, repository = "") => {
    const cwd = await chatFolder(context, chatId);
    if (!repository) return cwd;
    if (!(await repositoriesBelow(cwd)).includes(repository)) throw new LocalChatError("not_found", "This repository is not in the folder of the chat.");
    return join(cwd, repository);
  };
  return {
    async turns(chatId, { from, to, ignoreWhitespace }) {
      await chatFolder(context, chatId);
      // From 0, T3 finds the start of the chat itself, also when a fork or an import has no checkpoint 0.
      const range = { threadId: id<never>(chatId), toTurnCount: to, ignoreWhitespace: ignoreWhitespace === true };
      const { diff, repositories } =
        from === 0
          ? await connection.call(ORCHESTRATION.getFullThreadDiff, range)
          : await connection.call(ORCHESTRATION.getTurnDiff, { ...range, fromTurnCount: from });
      const below = (repositories ?? []).map((repository) => ({ folder: repository.relativePath, patch: repository.diff }));
      return [{ folder: "", patch: diff }, ...below].filter(({ patch }) => patch);
    },

    async repositories(chatId) {
      return repositoriesBelow(await chatFolder(context, chatId));
    },

    async preview(chatId, { source, baseRef, commitSha, ignoreWhitespace, repository }) {
      if (source === "commit" && !commitSha) throw new LocalChatError("invalid", "A commit preview needs commitSha.");
      const cwd = await repositoryFolder(chatId, repository);
      const input: RpcInput<typeof WS_METHODS.reviewGetDiffPreview> = {
        cwd,
        ignoreWhitespace: ignoreWhitespace === true,
        ...(baseRef ? { baseRef: id(baseRef) } : {}),
        ...(source === "commit" ? { commitSha: commitSha! } : { sourceKind: source === "branch" ? "branch-range" : "working-tree" }),
      };
      const { sources } = await connection.call(WS_METHODS.reviewGetDiffPreview, input);
      const kind = source === "branch" ? "branch-range" : source;
      const found = sources.find((entry) => entry.kind === kind);
      return {
        patch: found?.diff ?? "",
        truncated: found?.truncated === true,
        baseRef: found?.baseRef ?? null,
        headRef: found?.headRef ?? null,
        commit: source === "commit" ? null : await oldSide(cwd, source === "branch" ? found?.baseRef : null),
      };
    },

    async commits(chatId, baseRef, repository) {
      const { commits, truncated } = await connection.call(WS_METHODS.reviewGetBranchCommits, {
        cwd: await repositoryFolder(chatId, repository),
        ...(baseRef ? { baseRef: id(baseRef) } : {}),
      });
      return { commits: commits.map(({ sha, subject, committedAt }) => ({ sha, subject, committedAt: String(committedAt) })), truncated };
    },
  };
}
