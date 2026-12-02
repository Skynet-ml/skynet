// The repository or folder a chat works in.
// Import-free so `node --test` can load it without the `@/` path alias.

/** Where a chat's repository lives; "local" is a folder on this computer. */
export type WorkspaceProvider = "github" | "gitlab" | "bitbucket" | "local";

/** The repository or folder that a chat is bound to. */
export interface ChatWorkspace {
  provider: WorkspaceProvider;
  /** `owner/name` on a hosted provider; null for a local folder. */
  repository: string | null;
  /** The absolute folder path for provider "local"; null otherwise. */
  path: string | null;
  /** The repository's branch; null or missing is its default branch. A folder has none. */
  branch?: string | null;
}

/** The server's shape of a chat's workspace. */
export interface RawWorkspace {
  repo_provider: WorkspaceProvider;
  repository: string | null;
  repo_path: string | null;
  repo_branch?: string | null;
}

const PROVIDERS: ReadonlySet<string> = new Set(["github", "gitlab", "bitbucket", "local"]);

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

/** The full name of a workspace: `owner/name`, or the folder path. */
export function workspaceFullName(workspace: ChatWorkspace): string {
  return (workspace.provider === "local" ? workspace.path : workspace.repository) ?? "";
}

/**
 * The key that names one repository or folder, so two chats in it match.
 * GitHub, GitLab and Bitbucket ignore the case of `owner/name`; a folder path keeps its case.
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
