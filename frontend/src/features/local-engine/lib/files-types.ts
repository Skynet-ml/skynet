/** The engine's shapes for changes, Git, pull requests, project files and media. They mirror `types.ts` of the adapter. */

export interface EnginePreview {
  readonly patch: string;
  readonly truncated: boolean;
  readonly baseRef: string | null;
  readonly headRef: string | null;
  /** The commit that the changes start from; null before the first commit. */
  readonly commit: string | null;
}

/** A commit that the diff can show. `repository` is empty for the chat's own one, else the path of a nested one. */
export interface EngineCommit {
  readonly sha: string;
  readonly subject: string;
  readonly repository: string;
}

export interface EngineRef {
  readonly name: string;
  readonly isRemote: boolean;
  readonly current: boolean;
  readonly isDefault: boolean;
  readonly worktreePath: string | null;
}

/** One repository of the chat's folder. The folder itself has an empty path. */
export interface RepositoryGitStatus {
  readonly path: string;
  /** The name of its folder. */
  readonly name: string;
  readonly submodule: boolean;
  readonly status: GitStatus;
}

export type GitAction = "commit" | "push" | "create_pr" | "commit_push" | "commit_push_pr";
export type GitPhase = "branch" | "commit" | "push" | "pr";

export interface GitStatus {
  readonly isRepository: boolean;
  readonly hasRemote: boolean;
  readonly branch: string | null;
  readonly isDefaultBranch: boolean;
  readonly files: ReadonlyArray<{
    readonly path: string;
    readonly added: number;
    readonly removed: number;
  }>;
  /** Null until the remote answered. */
  readonly remote: {
    readonly hasUpstream: boolean;
    readonly ahead: number;
    readonly behind: number;
    readonly aheadOfDefault: number | null;
    readonly pullRequest: {
      readonly number: number;
      readonly title: string;
      readonly url: string;
      readonly state: "open" | "closed" | "merged";
      readonly isDraft: boolean;
    } | null;
  } | null;
}

export type GitRunEvent =
  | { readonly type: "phase"; readonly phase: GitPhase }
  | { readonly type: "output"; readonly text: string }
  | { readonly type: "failed"; readonly phase: string | null; readonly message: string }
  | {
      readonly type: "done";
      readonly branch: string | null;
      readonly commit: string | null;
      readonly pushed: boolean;
      readonly pullRequest: {
        readonly url: string;
        readonly number: number | null;
        readonly created: boolean;
      } | null;
    };

export interface LinkedPullRequest {
  readonly repository: string;
  readonly number: number;
  readonly url: string;
  readonly title: string | null;
  readonly state: "open" | "closed" | "merged" | null;
  readonly isDraft: boolean;
  readonly branch: string | null;
  /** Only for an open pull request. */
  readonly checks: "passing" | "failing" | "pending" | null;
  readonly review: "approved" | "changes-requested" | "review-required" | null;
  readonly author: string | null;
  readonly additions: number | null;
  readonly deletions: number | null;
  /** The pull request that the chat works on now. One link at most has it. */
  readonly current: boolean;
  /** Lowest first in the orders "blocked" and "ready to merge" of T3. */
  readonly blockedRank: number;
  readonly readyRank: number;
  /** The same for each pull request of one stack. */
  readonly stack: string;
  /** The layers below this one that the chat links too. */
  readonly depth: number;
  /** On the first layer of a stack: how many layers the chat links. */
  readonly stackSize: number | null;
  readonly watching: boolean;
}

export interface EngineFile {
  readonly text: string;
  readonly size: number;
  readonly truncated: boolean;
  /** Null when the file cannot be saved, for example because only a part of it was read. */
  readonly revision: string | null;
}
