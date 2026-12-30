export interface ChangedFile {
  path: string;
  added: number;
  removed: number;
}

/** One repository in the folder of the chat. */
export interface RepositoryStatus {
  /** Path from the folder of the chat. The main repository has an empty path. */
  path: string;
  /** A submodule: the main repository records which commit of it to use. */
  submodule?: boolean;
  /** Null when no branch is checked out, as after a submodule update. */
  branch: string | null;
  defaultBranch?: boolean;
  hasRemote: boolean;
  /** Commits that are not on the remote. */
  ahead: number;
  files: ChangedFile[];
}

export type CommitStep = "commit" | "commit_push" | "push";

export interface CommitRequest {
  repository: string;
  step: CommitStep;
  /** Empty: the CLI of the agent writes it. */
  message?: string;
  files?: string[];
  newBranch?: boolean;
}

/** What the last action does, or how it ended. */
export type CommitRun =
  | { state: "working"; repository: string; phase: "commit" | "push" }
  | { state: "done"; repository: string; step: CommitStep }
  | { state: "failed"; repository: string; output?: string };
