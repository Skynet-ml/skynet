// The worktree choice of a local chat: T3's rules for the defaults, the names and the last worktree.
// Free of `@/` value imports so `node --test` can load it.

import type {
  ProjectWorktreeSettings,
  WorktreeBranch,
  WorktreeOptions,
  WorktreeSettings,
} from "@/shared/lib/api";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { projectOf, workspaceKey, type ChatWorkspace } from "./chat-workspace.ts";

/** What the server knows about the folder of a new chat. */
export interface WorktreeSetup {
  options: WorktreeOptions;
  settings: WorktreeSettings;
  project: ProjectWorktreeSettings;
}

/** A worktree of another chat that a new chat can use too. */
export interface PreviousWorktree {
  path: string;
  branch: string | null;
}

interface ChatRow {
  id: string;
  updatedAt: string;
  archivedAt?: string | null;
  workspace?: ChatWorkspace | null;
}

const repositoriesKey = (project: string) => `skynet:worktree-repositories:${project}`;

/** The repositories that the user last chose for a new worktree of this project, or null. */
export function rememberedRepositories(project: string | null): string[] | null {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(repositoriesKey(project ?? "")) ?? "null");
    return Array.isArray(saved) ? saved.filter((path) => typeof path === "string") : null;
  } catch {
    // Blocked storage remembers no choice.
    return null;
  }
}

export function rememberRepositories(project: string | null, paths: readonly string[]): void {
  try {
    window.localStorage.setItem(repositoriesKey(project ?? ""), JSON.stringify(paths));
  } catch {
    // Blocked storage: the choice counts for this chat only.
  }
}

/** The start of a new worktree that the user did not change. */
export function newWorktree(workspace: ChatWorkspace, setup: WorktreeSetup): ChatWorkspace {
  const { options, settings } = setup;
  const base = options.default_base ?? options.current_branch;
  const repositories = rememberedRepositories(workspace.path);
  return {
    ...projectOf(workspace),
    envMode: "worktree",
    ...(base && { worktreeBase: base }),
    worktreeFromOrigin: settings.start_from_origin,
    ...(repositories && { worktreeRepositories: repositories }),
  };
}

/** The mode of a new chat that the user did not change: the project's, then the general one. */
export function defaultEnvMode({
  settings,
  project,
}: Pick<WorktreeSetup, "settings" | "project">): "local" | "worktree" {
  return project.default_env_mode ?? settings.default_env_mode;
}

/**
 * Give a new chat the default worktree choice.
 *
 * The user's own choice wins, then the project's default, then the general one. The result is
 * derived, never stored, so defaults that load late cannot replace a choice.
 */
export function withWorktreeDefaults(
  workspace: ChatWorkspace | null,
  setup: WorktreeSetup | null,
): ChatWorkspace | null {
  if (!workspace || workspace.provider !== "local" || !setup?.options.git) return workspace;
  if (workspace.envMode) return workspace;
  const mode = defaultEnvMode(setup);
  return mode === "worktree" ? newWorktree(workspace, setup) : { ...workspace, envMode: "local" };
}

/** The worktree that the project's newest other chat uses, or null. The current one is no choice. */
export function previousWorktree(
  chats: readonly ChatRow[],
  workspace: ChatWorkspace | null,
  currentId: string | null = null,
): PreviousWorktree | null {
  if (!workspace) return null;
  const key = workspaceKey(workspace);
  let newest: ChatRow | null = null;
  for (const chat of chats) {
    if (chat.id === currentId || chat.archivedAt || !chat.workspace?.worktreePath) continue;
    if (chat.workspace.worktreePath === workspace.worktreePath) continue;
    if (workspaceKey(chat.workspace) !== key) continue;
    if (!newest || Date.parse(chat.updatedAt) > Date.parse(newest.updatedAt)) newest = chat;
  }
  const found = newest?.workspace;
  return found?.worktreePath
    ? { path: found.worktreePath, branch: found.worktreeBranch ?? null }
    : null;
}

/** A new chat in a worktree that is already there. */
export function inWorktree(workspace: ChatWorkspace, previous: PreviousWorktree): ChatWorkspace {
  return {
    ...projectOf(workspace),
    envMode: "worktree",
    worktreePath: previous.path,
    ...(previous.branch && { worktreeBranch: previous.branch }),
  };
}

/** The last part of a folder path. */
export function folderName(path: string): string {
  return path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;
}

/** Whether the base comes from the remote although its name is a local branch. */
export function startsFromRemote(
  workspace: ChatWorkspace,
  branches: readonly WorktreeBranch[],
): boolean {
  if (!workspace.worktreeFromOrigin) return false;
  return !branches.find((branch) => branch.name === workspace.worktreeBase)?.remote;
}

const WORKTREE_ERROR = "agent.worktree.";

/** Whether a turn ended because the chat has no usable worktree. */
export function isWorktreeError(code: string | null | undefined): boolean {
  return code?.startsWith(WORKTREE_ERROR) ?? false;
}

/** Sent on `window` after the user saves a worktree setting, so an open new chat takes it. */
export const WORKTREE_SETTINGS_EVENT = "skynet:worktree-settings";
