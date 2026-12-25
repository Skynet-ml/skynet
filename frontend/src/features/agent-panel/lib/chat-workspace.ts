// The repository or folder a chat works in.
// Import-free so `node --test` can load it without the `@/` path alias.

/** Where a chat's repository lives; "local" is a folder on this computer. */
export type WorkspaceProvider = "github" | "gitlab" | "local";

/** A GitHub repository that the user added to a web chat's own one. */
export interface ExtraRepository {
  /** `owner/name`. */
  repository: string;
  /** Null is the repository's default branch. */
  branch: string | null;
}

/** The most repositories that a chat can have next to its own one; the server has the same limit. */
export const MAX_EXTRA_REPOSITORIES = 4;

/** The repository or folder that a chat is bound to. */
export interface ChatWorkspace {
  provider: WorkspaceProvider;
  /** `owner/name` on a hosted provider; null for a local folder. */
  repository: string | null;
  /** The absolute folder path for provider "local"; null otherwise. */
  path: string | null;
  /** The repository's branch; null or missing is its default branch. A folder has none. */
  branch?: string | null;
  /** The repositories that the user added; only a web chat in a GitHub repository has them. */
  extras?: ExtraRepository[];
}

/** The server's shape of an added repository. */
export interface RawExtraRepository {
  repository: string;
  repo_branch: string | null;
}

/** The server's shape of a chat's workspace. */
export interface RawWorkspace {
  repo_provider: WorkspaceProvider;
  repository: string | null;
  repo_path: string | null;
  repo_branch?: string | null;
}

const PROVIDERS: ReadonlySet<string> = new Set(["github", "gitlab", "local"]);

const text = (value: unknown): string | null =>
  typeof value === "string" && value.trim() ? value : null;

/** Read the server's `workspace` field; anything missing or malformed reads as no workspace. */
export function parseWorkspace(raw: unknown): ChatWorkspace | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.repo_provider !== "string" || !PROVIDERS.has(r.repo_provider)) return null;
  const provider = r.repo_provider as WorkspaceProvider;
  const repository = text(r.repository);
  const path = text(r.repo_path);
  if (provider === "local" ? !path : !repository) return null;
  return {
    provider,
    repository: provider === "local" ? null : repository,
    path: provider === "local" ? path : null,
    branch: provider === "local" ? null : text(r.repo_branch),
  };
}

/** The server's shape of `workspace`; null clears the binding. */
export function rawWorkspace(workspace: ChatWorkspace | null): RawWorkspace | null {
  if (!workspace) return null;
  return {
    repo_provider: workspace.provider,
    repository: workspace.repository,
    repo_path: workspace.path,
    repo_branch: workspace.provider === "local" ? null : (workspace.branch ?? null),
  };
}

/** Read the server's `extra_repositories` field. */
export function parseExtras(raw: unknown): ExtraRepository[] {
  if (!Array.isArray(raw)) return [];
  return (raw as unknown[]).flatMap((item) => {
    const { repository, repo_branch } = (item ?? {}) as Record<string, unknown>;
    const name = text(repository);
    return name ? [{ repository: name, branch: text(repo_branch) }] : [];
  });
}

/** The server's shape of a workspace's added repositories. */
export function rawExtras(workspace: ChatWorkspace | null): RawExtraRepository[] {
  return (workspace?.extras ?? []).map(({ repository, branch }) => ({
    repository,
    repo_branch: branch,
  }));
}

/**
 * Give a workspace these added repositories, by the server's rule: only a GitHub repository has
 * them, and its own repository is not one of them.
 */
export function withExtras(
  workspace: ChatWorkspace | null,
  extras: readonly ExtraRepository[] = [],
): ChatWorkspace | null {
  if (!workspace) return null;
  const { extras: _old, ...own } = workspace;
  const kept =
    workspace.provider === "github"
      ? extras.filter(
          (extra) => extra.repository.toLowerCase() !== workspace.repository?.toLowerCase(),
        )
      : [];
  return kept.length > 0 ? { ...own, extras: kept } : own;
}

/** The full name of a workspace: `owner/name`, or the folder path. */
export function workspaceFullName(workspace: ChatWorkspace): string {
  return (workspace.provider === "local" ? workspace.path : workspace.repository) ?? "";
}

/**
 * The key that names one repository or folder, so two chats in it match.
 * GitHub and GitLab ignore the case of `owner/name`; a folder path keeps its case.
 */
export function workspaceKey(workspace: ChatWorkspace): string {
  if (workspace.provider === "local") {
    return `local:${(workspace.path ?? "").replace(/(.)[\\/]+$/, "$1")}`;
  }
  return `${workspace.provider}:${(workspace.repository ?? "").trim().toLowerCase()}`;
}

/** The short name of a workspace: the `name` of `owner/name`, or the folder's own name. */
export function workspaceShortName(workspace: ChatWorkspace): string {
  const full = workspaceFullName(workspace).replace(/[\\/]+$/, "");
  return full.split(/[\\/]/).pop() || full;
}
