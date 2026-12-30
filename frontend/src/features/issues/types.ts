export type Load = "ready" | "loading" | "failed";

export interface IssueState {
  id: string;
  /** The own name of a tracker, "In Review". Empty for GitHub: then Skynet uses its own words. */
  name: string;
  category: "open" | "closed";
  /** Why it is closed, when the tracker says so. */
  reason: "completed" | "not-planned" | null;
}

export interface IssueLabel {
  name: string;
  /** A CSS color from the tracker. */
  color: string;
}

export interface IssueSummary {
  id: string;
  /** What people call it: "#41" or "ACME-41". */
  key: string;
  /** The repository, or the team of a tracker without repositories. */
  repository: string;
  title: string;
  url: string;
  author: string;
  state: IssueState;
  createdAt: string;
  updatedAt: string;
  assignees: string[];
  labels: IssueLabel[];
  comments: number;
  assignedToMe: boolean;
  openedByMe: boolean;
  mentionsMe: boolean;
}

export type IssueChange =
  | "closed"
  | "reopened"
  | "labeled"
  | "unlabeled"
  | "assigned"
  | "unassigned"
  | "renamed"
  | "referenced"
  | "moved";

export type IssueEvent = { id: string; author: string; createdAt: string } & (
  | { kind: "comment"; body: string }
  | { kind: IssueChange; what: string }
);

export interface IssuePull {
  id: string;
  repository: string;
  number: number;
  title: string;
  state: "open" | "closed" | "merged";
  /** The merge of this pull request closes the issue. */
  closes: boolean;
}

export interface LinkedChat {
  id: string;
  title: string;
}

export interface IssueDetail {
  body: string;
  /** What this account can change. Nothing in the list means read only. */
  can: Array<"edit" | "comment" | "state" | "labels" | "assignees">;
  states: IssueState[];
  allLabels: IssueLabel[];
  people: string[];
  events: IssueEvent[];
  hasOlder: boolean;
  commentsFailed: boolean;
  pulls: IssuePull[];
  chats: LinkedChat[];
}

export interface NewIssue {
  repository: string;
  title: string;
  body: string;
}

export interface IssueActions {
  reload: () => void;
  create: (issue: NewIssue) => void;
  edit: (id: string, change: { title: string; body: string }) => void;
  comment: (id: string, body: string) => void;
  setState: (id: string, state: IssueState) => void;
  setLabels: (id: string, labels: IssueLabel[]) => void;
  setAssignees: (id: string, people: string[]) => void;
  loadOlder: (id: string) => void;
  startChat: (id: string) => void;
  openChat: (chat: string) => void;
  linkChat: (id: string, chat: LinkedChat) => void;
  unlinkChat: (id: string, chat: string) => void;
  openPull: (pull: string) => void;
}
