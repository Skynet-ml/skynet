import type {
  IssueDetail as TrackerIssue,
  IssuePage,
  IssueReactionContent,
  IssueQuery,
  IssueState,
  IssueSummary,
} from "@/features/local-engine/types";

export type { IssueEvent, IssueState, IssueSummary } from "@/features/local-engine/types";

export type Load = "ready" | "loading" | "failed";
export type IssueLabel = IssueSummary["labels"][number];
export type IssuePull = TrackerIssue["pulls"][number];
export type LinkedChat = TrackerIssue["chats"][number];

export interface IssueDetail extends TrackerIssue {
  /** What the repository offers. Empty until it answers. */
  allLabels: readonly IssueLabel[];
  people: readonly string[];
}

/** A repository, or a team of a tracker without repositories. */
export type IssuePlace = Pick<IssuePage["places"][number], "id" | "name" | "host" | "canCreate">;

/** The tracker applies all of them, so they also find issues that no page showed yet. */
export type IssueFilters = Pick<IssueQuery, "scope" | "state" | "sort"> & {
  /** The id of a place. */
  repository: string | null;
  query: string;
};

export interface NewIssue {
  /** The id of a place. */
  repository: string;
  title: string;
  body: string;
  /** What the chosen template sets. */
  labels?: readonly string[];
  assignees?: readonly string[];
}

export type Reacts = (content: IssueReactionContent, on: boolean) => void;

/** Each promise tells whether the tracker took the change. A refused change already showed its message. */
export interface IssueActions {
  reload: () => void;
  edit: (change: { title: string; body: string }) => Promise<boolean>;
  comment: (body: string) => Promise<boolean>;
  /** Null reacts to the issue itself. */
  react: (comment: string | null, ...reaction: Parameters<Reacts>) => void;
  setState: (state: IssueState) => void;
  setLabels: (labels: readonly IssueLabel[]) => void;
  setAssignees: (people: readonly string[]) => void;
  loadOlder: () => void;
  startChat: () => void;
  openChat: (chat: string) => void;
  linkChat: (chat: LinkedChat) => void;
  unlinkChat: (chat: string) => void;
  openPull: (pull: string) => void;
}
