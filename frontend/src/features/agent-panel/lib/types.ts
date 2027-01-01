import type { WorkflowSpec } from "@/shared/types/api";
import type { DataMode, OptimizerChoice } from "@/shared/types/unified-run";
import type { ModelParts } from "@/shared/ui/agent/model-parts";
import type { ProviderNotice, TodoList } from "@/shared/ui/agent/types";

import type { ChatSchedule } from "./chat-schedules";

export type { ProviderNotice, TodoList };

export type { ChatMode } from "@/shared/lib/chat-mode";

/** What a local CLI's own approval request asks for. */
export type ApprovalKind = "command" | "file_change" | "file_read" | "mcp_tool" | "other";

/** One prior turn sent with every generalist SSE request. */
export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
  // Compact trace of the tools an assistant turn ran, so the next turn can
  // reason about earlier results instead of only the prose reply.
  tool_calls?: Array<{ tool: string; status: "done" | "error"; result?: string }>;
  /** The saved message id; the backend stores a compaction on the user message it names. */
  id?: number;
  /** User turns only: the files the turn attached, so the model knows they existed. */
  media?: Array<{ name: string; kind: string }>;
  /** User turns only: the places in `content` that the user did not write, in code points (`partsToWire`). */
  model_parts?: ModelParts;
}

/**
 * Snapshot of the submit wizard exposed to the generalist agent.
 *
 * Mirrors the backend ``WizardState``: the keys ``tools_for`` reads to
 * phase tool exposure, and the write surface for ``update_wizard_state`` —
 * every field the agent may patch flows 1:1 into the wizard's own state.
 */
export interface WizardState {
  job_name?: string;
  job_description?: string;
  is_private?: boolean;
  task_objective?: string;
  task_background?: string;
  /** The repository a repository run optimizes, as `owner/name`. */
  repository?: string;
  /** The host of `repository`, or `local` for a folder on this computer; the user picks it, the agent only reads it. */
  repo_provider?: "github" | "gitlab" | "local";
  /** The absolute path of the folder a `local` run uses; the user picks it, the agent only reads it. */
  repo_path?: string;
  /** The ref the run starts from: its pinned commit, else its branch; unset for the default branch. */
  repo_branch?: string;
  /** The agent created `repository` on GitHub, so the run request marks it `created_by_skynet`. */
  repo_created_by_skynet?: boolean;
  /** Whether the user linked a GitHub account; unset until the wizard knows. */
  github_connected?: boolean;
  /**
   * The app's check that Skynet can reach `repo_checked`: still running, verified (`ok`), failed with
   * no answer from the host (`unchecked`, the run may go), or refused; unset for a local folder.
   */
  repo_check?: "checking" | "ok" | "unchecked" | "unverified";
  /** The repository `repo_check` is for; another value than `repository` means the status is stale. */
  repo_checked?: string;
  data_mode?: DataMode;
  dataset_ready?: boolean;
  columns_configured?: boolean;
  staged_dataset_id?: string;
  // Id of a saved library dataset the run submits by reference (durable),
  // set when the user picks from the library instead of uploading. Mutually
  // exclusive with staged_dataset_id.
  source_dataset_id?: string;
  dataset_columns?: string[];
  /** How many input/output pairs the attached dataset holds; the agent warns when too few are held out. */
  dataset_case_count?: number;
  input_fields?: string[];
  expected_field?: string;
  split_fractions?: { train: number; val: number; test: number };
  shuffle?: boolean;
  seed?: number;
  optimizer_choice?: OptimizerChoice;
  // The code agent still authors through these until it moves to the
  // unified workspace; the backend ignores them.
  optimizer_name?: string;
  workflow?: WorkflowSpec;
  model_config?: Record<string, unknown>;
  model_configured?: boolean;
  reflection_model_config?: Record<string, unknown>;
  /** The run's spending limit in cents; null = no cap. */
  max_cost_cents?: number | null;
  /** The least the spending limit may be: the low end of the run's estimate, in cents. */
  spending_floor_cents?: number;
  /** The balance that funds the run, in cents; absent while unknown and for a This Mac run. */
  wallet_balance_cents?: number;
  run_code?: string;
  metric_code?: string;
  /** A repository run's ascent.toml in the setup draft; only the Metric screen's workspace tools write it. */
  ascent_toml?: string;
  /** The other repository files in the setup draft, by path; the run writes them over its checkout. */
  workspace_files?: Record<string, string>;
  /** The folder files the Mac setup agent's shell deleted; the run removes them. Sent whole. */
  workspace_deleted?: string[];
  /** The local folder's `.env` names saved with another value that the user has not decided on (SKY-994). Names only. */
  env_secret_clashes?: string[];
  /** The commit the agent read the draft files at; the run refuses them on any other commit. */
  workspace_base?: string;
  /** The wizard screen on view; the agent may edit only the fields on it. */
  wizard_screen?: string;
  /** Notes screen agents left for later screens, oldest first. */
  screen_notes?: ScreenNote[];
  /** What the Continue button refuses on the screen on view. */
  screen_issue?: string;
  /** The later screen a go-back left from; Continue returns there. */
  return_screen?: string;
  /** The screen the wizard's Continue shows next; the agent's Continue names it as ``screen_nav.to``. */
  next_screen?: string;
  /** The setup is a copy of an earlier run, so the agent waits for the user. */
  cloned_run?: boolean;
  /** The wizard is a chat's Setup tab, not the /submit page; only there can the agent launch the setup. */
  setup_tab?: boolean;
}

/** A note one wizard screen's agent left for the screens after it. */
export interface ScreenNote {
  screen: string;
  note: string;
}

export interface ToolStartPayload {
  id: string;
  tool: string;
  reason: string;
  arguments: Record<string, unknown>;
  /** A local CLI item's kind, for example `command`, `file_change` or `subagent`. */
  kind?: string;
  /** The subagent call that ran this item. */
  parentId?: string;
  /** Whether a stop can reach this subagent; the server sends it for subagents only. */
  stoppable?: boolean;
  /** The CLI's own id of a call of a Skynet tool: the same in the events of the turn and of the tool. */
  nativeId?: string;
}

/** One file a local CLI item changed, with its unified diff. */
export interface FileChange {
  path: string;
  change: string;
  diff: string;
  /** The source path of a moved or copied file. */
  oldPath?: string;
}

/** One image of a tool call: a stored file, or why there is none. */
export interface ToolMedia {
  id?: string;
  name?: string;
  kind: "image";
  width?: number;
  height?: number;
  problem?: string;
}

export interface ToolEndPayload {
  id: string;
  tool: string;
  status: string;
  /** The server says that this is Skynet's own tool. Without it, `tool` and `result` come from outside. */
  own?: true;
  /** The CLI's own id of a call of a Skynet tool: the same in the events of the turn and of the tool. */
  nativeId?: string;
  result?: unknown;
  /** The files a local CLI item changed. */
  changes?: FileChange[];
  /** The exit code of a local CLI command. */
  exitCode?: number;
  /** The images the call made, viewed or returned, as the chat's stored files. */
  media?: ToolMedia[];
  /** The call started work that goes on after it ends, such as a background subagent. */
  background?: boolean;
  /** How a script ended and what it printed, for its row. */
  outcome?: object;
  /** False when no stop reaches that work alone: its CLI ends it with the reply. */
  stoppable?: false;
  /** Why a model that the user tagged got no subagent; the row stands for that model. */
  startFailure?: string;
  /** The call drew a page or an MCP app, which the local engine keeps. */
  visual?: "html" | "app";
}

/** One choice of a local CLI question. */
interface UserInputOption {
  label: string;
  description: string;
}

/** One question a local CLI asks the user. */
export interface UserInputQuestion {
  id: string;
  question: string;
  header: string;
  options: UserInputOption[];
  multiSelect: boolean;
  /** The most options the user may pick; missing when there is no limit. */
  maxSelections?: number;
  /** The question can stay empty. */
  optional?: boolean;
  /** An MCP server asks, so the card has a button that declines its form. */
  skippable?: boolean;
  /** The question takes only accept or decline. */
  confirm?: boolean;
  /** The web page that the user opens before a `confirm` answer. */
  link?: string;
}

/** A local CLI waits for the user's answers to these questions. */
export interface UserInputRequestPayload {
  requestId: string;
  questions: UserInputQuestion[];
  /** The subagent call that asks; the chat's own turn has none. */
  parentId?: string;
}

/** A turn moved to another account of its CLI because the chat's account had no quota left. */
export interface AccountSwitched {
  /** The CLI's provider id. */
  provider: string;
  /** The id of the account that the turn runs on now. */
  to: string;
}

/** A Codex goal and its state. */
export interface GoalUpdate {
  objective: string;
  status: string;
}

/** How a local CLI runs the next turn: normally, or only to write a plan. */
export type InteractionMode = "default" | "plan";

/** How long an approval lasts: this call only, or this tool for the rest of the chat. */
export type ApprovalScope = "once" | "conversation";

/** What the user picked besides yes or no: the scope, and a note with the decision. */
export interface ApprovalChoice {
  /**
   * `cancel` declines a local CLI's request and ends its turn on the server too. `always` lets the
   * CLI keep the permission after the chat, and only a request that offers it takes it.
   */
  scope?: ApprovalScope | "always" | "cancel";
  /** The agent reads it as the user's words; the backend keeps at most 500 characters. */
  note?: string;
}

/** The exact change that an approval sends; its hidden characters show as codes. */
export interface PullRequestApproval {
  repository: string;
  branch: string;
  base: string;
  /** Each changed file: git's letter for the change, the path, and its line counts and mode. */
  files: Array<{ change: string; path: string; note: string }>;
  /** Also the commit message. */
  title: string;
  body: string;
  diff: string;
  /** True when the diff holds only the start of a longer one. */
  truncated: boolean;
}

export interface PendingApprovalPayload {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  /** The exact text of each number that JavaScript changes, by its JSON pointer in `arguments`. */
  exact_numbers?: Record<string, string>;
  /** True when "Allow for this chat" may cover this tool. */
  chat_rule?: boolean;
  /** True when a note with a yes reaches the agent. */
  comment?: boolean;
  /** The auto-review stopped this call; the user can approve it anyway. */
  auto_review?: { denied: true };
  /** A local CLI's own approval: what it asks for, its one-line title and its detail. */
  kind?: ApprovalKind;
  title?: string;
  detail?: string;
  /** What `open_draft_pull_request` sends to GitHub. */
  pull_request?: PullRequestApproval;
  /** Why the local CLI asks. */
  reason?: string;
  /** False when the CLI cannot remember the choice for the chat. */
  session_scope?: boolean;
  /** A warning on the "for this session" answer only, as T3 Code's Antigravity gives it. */
  session_warning?: string;
  /** The answers the CLI offers; a missing list offers all four. */
  options?: ApprovalOffer[];
  /** The subagent call that asks; the chat's own turn has none. */
  parentId?: string;
  /** What a schedule tool's call is about: which chat it runs in, and with which rights. */
  schedule?: ScheduleApproval;
}

/** The fields of a schedule that say what runs and when. */
export type SchedulePlan = Pick<
  ChatSchedule,
  "kind" | "interval_seconds" | "rule" | "timezone" | "next_at" | "target" | "prompt"
>;

export interface ScheduleApproval {
  title: string | null;
  chat_title: string | null;
  this_chat: boolean;
  trust_mode: string;
  /** What runs and when, as it will be stored; absent for a call that only pauses or deletes. */
  plan?: SchedulePlan;
}

/** A local CLI's approval answer, as the backend names T3 Code's decisions. */
export type ApprovalOffer = "accept" | "accept_for_session" | "accept_always" | "decline" | "cancel";

export interface ApprovalResolvedPayload {
  id: string;
  tool: string;
  approved: boolean;
  scope?: ApprovalScope;
  /** The note the user sent with the decision. */
  note?: string;
  /** The auto-review denied this call before the user decided. */
  auto_review_denied?: boolean;
}
