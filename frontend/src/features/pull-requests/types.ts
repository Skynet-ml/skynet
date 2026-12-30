import type { ReactNode } from "react";
import type { DiffLine } from "@/features/submit/diff";

export type Load = "ready" | "loading" | "failed";
export type PullState = "open" | "closed" | "merged";
export type ReviewDecision = "approved" | "changes-requested" | "review-required" | "none";
export type ChecksState = "passing" | "failing" | "pending" | "none";
export type Verdict = "comment" | "approve" | "request-changes";
export type MergeMethod = "merge" | "squash" | "rebase" | "fast-forward";
export type PullAction =
  | "ready"
  | "draft"
  | "close"
  | "reopen"
  | "delete-branch"
  | "update-branch"
  | "enable-auto-merge"
  | "disable-auto-merge"
  | "revert"
  | "approve-workflows";

export interface PullSummary {
  /** The address of the pull request on its host. */
  id: string;
  repository: string;
  number: number;
  title: string;
  url: string;
  author: string;
  state: PullState;
  isDraft: boolean;
  headBranch: string;
  baseBranch: string;
  additions: number;
  deletions: number;
  updatedAt: string;
  /** The user wrote it. */
  mine: boolean;
  /** The user must review it. */
  reviewRequested: boolean;
  review: ReviewDecision;
  checks: ChecksState;
  mergeability: "mergeable" | "conflicting" | "unknown";
}

export interface PullCheck {
  name: string;
  status:
    | "pending"
    | "action-required"
    | "success"
    | "failure"
    | "skipped"
    | "neutral"
    | "cancelled";
  description: string | null;
  url: string | null;
}

export interface PullComment {
  id: string;
  author: string;
  body: string;
  createdAt: string;
}

export interface PullThread {
  id: string;
  path: string;
  line: number | null;
  resolved: boolean;
  comments: PullComment[];
}

export type PullEvent =
  | ({ kind: "comment" } & PullComment)
  | ({ kind: "review"; verdict: Verdict } & PullComment)
  | { kind: "commit"; id: string; author: string; title: string; createdAt: string }
  | ({ kind: "thread"; createdAt: string } & PullThread);

export interface PullFile {
  path: string;
  additions: number;
  deletions: number;
  /** `changed` is a file that got new commits after the user marked it as viewed. */
  viewed: "no" | "yes" | "changed";
  /** The host did not send the lines: a binary or a very large file. */
  hunks: DiffLine[][] | null;
}

export interface PullDetail {
  body: string;
  checks: PullCheck[];
  /** Oldest first. */
  events: PullEvent[];
  files: PullFile[];
  behindBy: number;
  autoMerge: boolean;
  /** New commits are on the host, and the screen still shows the old ones. */
  newCommits: number;
  mergeMethods: MergeMethod[];
  /** What the host and the user's rights allow now. */
  actions: PullAction[];
  verdicts: Verdict[];
  canMerge: boolean;
}

/** A line comment that waits for the review. */
export interface DraftComment {
  id: string;
  path: string;
  line: number;
  endLine?: number;
  text: string;
}

/** Draws the Guide tab. Without it the tab is not there. */
export type GuideSlot = (view: {
  pull: PullSummary;
  detail: PullDetail;
  drafts: DraftComment[];
  setDrafts: (next: DraftComment[]) => void;
  /** Opens the review box; absent when the user cannot review. */
  openReview?: () => void;
}) => ReactNode;

/** The work that a chat starts with. */
export type ChatTask = "open" | "fix-checks" | "fix-conflicts" | "answer-reviews";

export interface PullActions {
  reload: () => void;
  openInChat: (id: string, task: ChatTask) => void;
  merge: (id: string, method: MergeMethod) => void;
  run: (id: string, action: PullAction) => void;
  /** False when the host did not take it, so the box keeps the text. */
  comment: (id: string, text: string) => Promise<boolean>;
  reply: (id: string, thread: string, text: string) => Promise<boolean>;
  resolve: (id: string, thread: string, resolved: boolean) => void;
  setViewed: (id: string, path: string, viewed: boolean) => void;
  submitReview: (
    id: string,
    review: { verdict: Verdict; body: string; comments: DraftComment[] },
  ) => Promise<boolean>;
  loadNewCommits: (id: string) => void;
}
