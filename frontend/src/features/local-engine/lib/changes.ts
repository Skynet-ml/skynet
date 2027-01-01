/** The changes and the branch of an engine chat, in the shapes that Skynet's changes pane and branch chip read. */
import type { ChatBranches, ChatChangedFile, ChatChanges } from "@/shared/lib/api";
import type { ChatCheckpoint, ChatSnapshot, ChatSummary } from "../types";
import { knownEngineChat, knownEngineChats, noteEngineChat } from "./chats";
import { engineCall } from "./client";
import type { EngineCommit, EnginePreview, EngineRef } from "./files-types";
import { MAX_FILE_LINES, MAX_SHOWN_FILES, readPatch } from "./patch";

/** The turn number that stands for all turns of the chat. */
export const WHOLE_CHAT = 0;

const WORKING: ReadonlySet<ChatSummary["status"]> = new Set([
  "starting",
  "running",
  "waiting",
  "queued",
]);

export const workFolder = (chat: ChatSummary) => chat.worktreePath ?? chat.folder;

export async function engineChat(id: string): Promise<ChatSummary> {
  return knownEngineChat(id) ?? (await engineCall<ChatSnapshot>("threads", "get", id)).chat;
}

/** Name the files of a nested repository from the chat's folder, as the agent does. */
const below = (folder: string, files: readonly ChatChangedFile[]): ChatChangedFile[] =>
  files.map((file) =>
    folder
      ? {
          ...file,
          path: `${folder}/${file.path}`,
          old_path: file.old_path && `${folder}/${file.old_path}`,
        }
      : file,
  );

/** Whether a commit is in the chat's own repository. */
export async function engineHasCommit(id: string, sha: string): Promise<boolean> {
  const { headRef } = await engineCall<EnginePreview>("changes", "preview", id, {
    source: "commit",
    commitSha: sha,
    repository: "",
    ignoreWhitespace: false,
  });
  return headRef === sha;
}

/**
 * Read what a chat changed. The changes of submodules and nested repositories are in it, except against a branch.
 *
 * Args:
 *   id: The chat.
 *   view: `turn` shows one turn, or `WHOLE_CHAT`. Else `commit` shows one commit. Else `against` names a branch; empty is the last commit.
 */
export async function engineChanges(
  id: string,
  view: { against: string; turn: number | null; commit: EngineCommit | null; ignoreSpace: boolean },
): Promise<ChatChanges> {
  const chat = await engineChat(id);
  const checkpoints = await engineCall<readonly ChatCheckpoint[]>("checkpoints", "list", id);
  const ready = checkpoints.filter((each) => each.ready && each.turnNumber > 0);
  const ignoreWhitespace = view.ignoreSpace;
  let files: ChatChangedFile[];
  let branch = chat.branch;
  let commit: string | null;
  if (view.turn !== null) {
    const last = Math.max(0, ...ready.map((each) => each.turnNumber));
    const range =
      view.turn === WHOLE_CHAT ? { from: 0, to: last } : { from: view.turn - 1, to: view.turn };
    const folders = await engineCall<ReadonlyArray<{ folder: string; patch: string }>>(
      "changes",
      "turns",
      id,
      { ...range, ignoreWhitespace },
    );
    files = folders.flatMap(({ folder, patch }) => below(folder, readPatch(patch)));
    // A rewind can give the same number to another turn, so the turn's id is in it.
    const end = ready.find((each) => each.turnNumber === range.to);
    commit = `${range.from}-${end?.turnId ?? range.to}`;
  } else if (view.commit) {
    const { sha, repository } = view.commit;
    const preview = await engineCall<EnginePreview>("changes", "preview", id, {
      source: "commit",
      commitSha: sha,
      repository,
      ignoreWhitespace,
    });
    files = below(repository, readPatch(preview.patch, preview.truncated));
    commit = sha;
  } else {
    const preview = await engineCall<EnginePreview>("changes", "preview", id, {
      ...(view.against
        ? { source: "branch", baseRef: view.against }
        : { source: "working-tree" }),
      ignoreWhitespace,
    });
    files = readPatch(preview.patch, preview.truncated);
    if (!view.against) {
      const nested = await engineCall<readonly string[]>("changes", "repositories", id);
      const patches = await Promise.all(
        nested.map((repository) =>
          engineCall<EnginePreview>("changes", "preview", id, {
            source: "working-tree",
            repository,
            ignoreWhitespace,
          }),
        ),
      );
      files.push(
        ...patches.flatMap(({ patch, truncated }, n) => below(nested[n]!, readPatch(patch, truncated))),
      );
    }
    branch = preview.headRef ?? branch;
    commit = preview.commit;
  }
  const sum = (key: "added" | "removed") => files.reduce((all, each) => all + (each[key] ?? 0), 0);
  return {
    repository: workFolder(chat).split(/[\\/]/).filter(Boolean).at(-1) ?? null,
    folder: "",
    branch,
    commit,
    file_count: files.length,
    added: sum("added"),
    removed: sum("removed"),
    uncounted: files.filter((each) => each.added === null).length,
    max_files: MAX_SHOWN_FILES,
    max_lines: MAX_FILE_LINES,
    files: files.slice(0, MAX_SHOWN_FILES),
    turns: ready.filter((each) => each.files.length > 0).map((each) => each.turnNumber),
  };
}

/** Read the full text of a changed file on both sides. A turn has none, because it keeps only its diff. */
export async function engineFileTexts(
  id: string,
  view: { against: string; commit: EngineCommit | null },
  file: ChatChangedFile,
): Promise<{ before: string; after: string }> {
  const nested =
    view.against || view.commit
      ? []
      : await engineCall<readonly string[]>("changes", "repositories", id);
  const repository =
    view.commit?.repository ??
    [...nested]
      .sort((a, b) => b.length - a.length)
      .find((folder) => file.path.startsWith(`${folder}/`)) ??
    "";
  const inside = (path: string) => (repository ? path.slice(repository.length + 1) : path);
  const source = view.commit ? "commit" : view.against ? "branch" : "working-tree";
  const { baseRef, headRef } = await engineCall<EnginePreview>("changes", "preview", id, {
    source,
    repository,
    ...(view.commit && { commitSha: view.commit.sha }),
    ...(view.against && { baseRef: view.against }),
  });
  return engineCall("changes", "fileContents", id, {
    source,
    change: file.change,
    baseRef: baseRef ?? null,
    headRef: headRef ?? null,
    oldPath: inside(file.old_path ?? file.path),
    path: inside(file.path),
    repository,
  });
}

/** Read the commits of the chat's branch, then those of each nested repository; newest first. */
export async function engineCommits(id: string): Promise<EngineCommit[]> {
  const nested = await engineCall<readonly string[]>("changes", "repositories", id);
  const lists = await Promise.all(
    ["", ...nested].map(async (repository) => {
      const { commits } = await engineCall<{
        commits: ReadonlyArray<{ sha: string; subject: string }>;
      }>("changes", "commits", id, "", repository);
      return commits.map(({ sha, subject }) => ({ sha, subject, repository }));
    }),
  );
  return lists.flat();
}

/**
 * Read the branches of a chat's work folder. A folder without Git has none.
 *
 * The backend answers only for a folder that the user picked, so a worktree chat asks its project folder.
 */
export async function engineBranches(id: string): Promise<ChatBranches> {
  return branchesOf(await engineChat(id));
}

async function branchesOf(chat: ChatSummary): Promise<ChatBranches> {
  const folder = workFolder(chat);
  const refs = await engineCall<readonly EngineRef[]>("worktrees", "listRefs", chat.folder);
  const tree = chat.worktreePath;
  const here = tree
    ? (refs.find((ref) => ref.worktreePath === tree) ?? refs.find((ref) => ref.name === chat.branch))
    : refs.find((ref) => ref.current);
  return {
    git: refs.length > 0,
    current: here?.name ?? null,
    base: refs.find((ref) => ref.isDefault)?.name ?? null,
    branches: refs.map((ref) => ({
      name: ref.name,
      remote: ref.isRemote,
      current: ref === here,
      default: ref.isDefault,
      // Git keeps a branch in one folder, so the project folder's branch is not free for the worktree.
      worktree_path: tree && ref.current && ref !== here ? chat.folder : ref.worktreePath,
    })),
    busy_chats: knownEngineChats()
      .filter((each) => each.id !== chat.id && WORKING.has(each.status) && workFolder(each) === folder)
      .map((each) => each.title),
  };
}

/** Switch the branch of a chat's work folder, or make a new branch there, and read the branches again. */
export async function switchEngineBranch(
  id: string,
  name: string,
  create: boolean,
): Promise<ChatBranches> {
  await engineCall("git", create ? "createBranch" : "switchBranch", id, name);
  return engineBranches(id);
}

/** Move a chat to the folder of another worktree, from its next turn on, and read the branches there. */
export async function moveEngineChat(id: string, path: string): Promise<ChatBranches> {
  await engineCall("worktrees", "move", id, path);
  // The engine's next list of chats comes a moment later.
  const { chat } = await engineCall<ChatSnapshot>("threads", "get", id);
  noteEngineChat(chat);
  return branchesOf(chat);
}
