import type { ReactNode } from "react";
import type {
  PullArtifact,
  PullBreakdown,
  PullReview,
  PullReviewerChoice,
  PullStack,
} from "@/features/local-engine/types";
import type { DiffLine } from "@/features/submit/diff";
import type { Reaction, ReactionContent } from "@/shared/lib/reactions";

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
  labels: ReadonlyArray<{ name: string; color: string | null }>;
  /** The place in a stack, in the list only. Position 1 merges first. */
  stack: { position: number; size: number } | null;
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
  url: string | null;
  /** The review that a line comment came with. */
  reviewUrl?: string;
  /** Null: the host takes no reactions here. */
  reactions: readonly Reaction[] | null;
  /** Null: this account cannot change the text. */
  editAs: "issue-comment" | "review-comment" | null;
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
  /** The path before the change, when it is not the same. */
  oldPath?: string;
  /** The answer left the lines out, and the host can give them for this one file. */
  withheld?: boolean;
  /** The file has unchanged lines that the hunks do not show. */
  unfolds?: "edited" | "renamed";
}

export interface PullDetail
  extends Pick<PullReview, "reactions" | "reviewers" | "can" | "queue" | "queueRemoval"> {
  body: string;
  /** The commit that the host has now. */
  head: string | null;
  /** The stack that this pull request is a part of. Its merge also merges the parts below it. */
  stack: PullStack | null;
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
  /** The host did not send the changes, so `files` is empty. */
  patchMissing: boolean;
}

/** A line comment that waits for the review. */
export interface DraftComment {
  id: string;
  path: string;
  line: number;
  endLine?: number;
  text: string;
}

/** Takes the new comments, or a change of the ones that wait at that moment. */
export type SetDrafts = (next: DraftComment[] | ((now: DraftComment[]) => DraftComment[])) => void;

/** Draws the Guide tab. Without it the tab is not there. */
export type GuideSlot = (view: {
  pull: PullSummary;
  detail: PullDetail;
  drafts: DraftComment[];
  setDrafts: SetDrafts;
  /** Opens the review box; absent when the user cannot review. */
  openReview?: () => void;
}) => ReactNode;

/** The work that a chat starts with. */
export type ChatTask = "open" | "fix-checks" | "fix-conflicts" | "answer-reviews";

export interface PullActions {
  reload: () => Promise<void>;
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
  /** Reads the lines of a withheld file. False when the host gave none. */
  loadLines: (path: string) => Promise<boolean>;
  /** The files of one commit of the pull request. */
  commitFiles: (sha: string) => Promise<PullFile[]>;
  /** The complete text of a changed file on both sides. */
  fullTexts: (file: PullFile) => Promise<{ before: string; after: string }>;
  /** The changed lines by type. Null when the host cannot tell. */
  breakdown: () => Promise<PullBreakdown | null>;
  /** The chats of this computer that work on the pull request. */
  chats: () => Promise<ReadonlyArray<{ id: string; title: string; archived: boolean }>>;
  /** Without a comment: a reaction to the pull request itself. */
  react: (comment: string | null, content: ReactionContent, on: boolean) => void;
  edit: (change: { title: string; body: string }) => Promise<boolean>;
  editComment: (comment: Pick<PullComment, "id" | "editAs">, body: string) => Promise<boolean>;
  labels: () => Promise<{ items: PickItem[]; more: boolean }>;
  setLabel: (label: PickItem, on: boolean) => void;
  reviewers: (query: string) => Promise<{ items: PickItem[]; more: boolean }>;
  requestReviewer: (reviewer: PickItem, on: boolean) => void;
  runStack: (action: "merge" | "enable-auto-merge" | "disable-auto-merge" | "rebase", method?: MergeMethod) => void;
  /** Uses this method first for the pull requests of this project. */
  keepMethod: (method: MergeMethod) => void;
  artifacts: (page: number, html?: { number: number; at: string }) => Promise<{
    items: readonly PullArtifact[];
    more: boolean;
    html: { source: string; preview: string } | null;
  }>;
}

/** One label or one reviewer that the user can add or remove. */
export interface PickItem {
  id: string;
  name: string;
  on: boolean;
  color?: string | null;
  kind?: PullReviewerChoice["kind"];
}
