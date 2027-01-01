import type { UsageCli } from "@/shared/lib/cli-providers";

export type Load = "ready" | "loading" | "failed";

export type RunStatus =
  | "running"
  | "waiting"
  | "paused"
  | "completed"
  | "stopped"
  | "cancelled"
  /** It started and found nothing to do. Hidden until the user asks for it. */
  | "skipped";

export interface WorkflowRun {
  id: string;
  title: string;
  workflow: string;
  status: RunStatus;
  /** Why it is paused, or why it ended early. */
  detail?: string;
  /** What the workflow gave back at its end, as markdown. */
  result?: string;
  /** The workflow has a new version, so this run cannot go on. */
  retired?: boolean;
  /** The step it is at now. */
  step?: string;
  stepsDone: number;
  /** The version of the workflow that this run follows. */
  version?: number;
  /** The run that started this one, and the step of that run. */
  parentId?: string;
  parentStep?: string;
  startedAt: string;
  updatedAt: string;
  endedAt?: string;
}

export type StepKind = "step" | "wait" | "agent" | "ask" | "sleep" | "queue";

export interface WorkflowStep {
  name: string;
  kind: StepKind;
  status: "running" | "completed" | "failed";
  attempts: number;
  /** What a wait waits for, or why a step failed. */
  detail?: string;
  /** The agent's closing words, or what the step gave back; markdown. */
  output?: string;
  /** The app is absent when the chat is gone. */
  agent?: { cli?: UsageCli; chatId: string };
  /** Runs before this one in the queue. */
  ahead?: number;
  wakesAt?: string;
  startedAt: string;
  endedAt?: string;
}

export interface QuestionChoice {
  value: string;
  description?: string;
  needsReason?: boolean;
}

export interface WorkflowQuestion {
  runId: string;
  /** The name of the ask step. */
  name: string;
  title: string;
  /** Markdown. */
  body?: string;
  choices: QuestionChoice[];
  askedAt: string;
  /** The chat of the agent whose work the question is about. */
  chatId?: string;
  answer?: { value: string; reason?: string; at: string };
}

/** A pull request, issue or page that the run touched. */
export interface WorkflowLink {
  kind: "pull-request" | "issue" | "page";
  title: string;
  url: string;
}

export interface WorkflowRunDetail {
  steps: WorkflowStep[];
  links: WorkflowLink[];
  /** The runs that this run started. */
  children: WorkflowRun[];
  parent?: { id: string; title: string };
}

export interface WorkflowFile {
  /** The file name, which is also its key. */
  name: string;
  source: string;
  /** When each starts: "every 1h", "webhook issues". None means by hand. */
  workflows: Array<{ name: string; triggers: string[] }>;
  /** Why the saved text does not run. The last version that did stays in use. */
  problems: Array<{ message: string; line?: number }>;
}

/** What the page shows beside the list. */
export type OpenItem = { kind: "run"; id: string } | { kind: "file"; name: string };

export interface RunActions {
  /** Resolves to false when the answer did not arrive. */
  answer: (runId: string, name: string, value: string, reason?: string) => Promise<boolean>;
  resume: (runId: string) => void;
  cancel: (runId: string) => void;
  openChat: (chatId: string) => void;
  openRun: (runId: string) => void;
  reloadRun: (runId: string) => void;
}

export interface FileActions {
  /** A new name makes a new file. Resolves to false when nothing was saved. */
  saveFile: (name: string, source: string) => Promise<boolean>;
  deleteFile: (name: string) => void;
  /** Starts a run now and opens it. Rejects when no run started. */
  startRun: (name: string, input?: string) => Promise<void>;
  /** Rejects when the engine did not turn them off. */
  turnOff: () => Promise<void>;
}
