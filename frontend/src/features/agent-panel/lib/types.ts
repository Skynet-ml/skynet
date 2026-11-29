import type { WorkflowSpec } from "@/shared/types/api";
import type { DataMode, OptimizerChoice } from "@/shared/types/unified-run";

/** Trust mode — how much the agent must ask before acting. */
export type TrustMode = "ask" | "auto_safe" | "yolo";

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
  repo_provider?: "github" | "gitlab" | "bitbucket" | "local";
  /** The absolute path of the folder a `local` run uses; the user picks it, the agent only reads it. */
  repo_path?: string;
  /** The ref the run starts from: its pinned commit, else its branch; unset for the default branch. */
  repo_branch?: string;
  /** The agent created `repository` on GitHub, so the run request marks it `created_by_skynet`. */
  repo_created_by_skynet?: boolean;
  /** Whether the user linked a GitHub account; unset until the wizard knows. */
  github_connected?: boolean;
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
  /** A This Mac run's budget: the share of each CLI plan's weekly limit it may use; empty = no limit. */
  plan_shares?: PlanShare[];
  /** Every plan limit the run's shares may name and what is left of it now (null with no reading); sent only for a This Mac run, the agent only reads it. */
  plan_remainders?: PlanRemainder[];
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
}

/** The CLI whose plan a This Mac run uses. */
export type PlanCli = "codex" | "claude";

/** One weekly plan limit: the plan's own, or one model's (`model:<name>`). */
export type PlanLimit = "weekly" | `model:${string}`;

/** The share of one weekly limit a This Mac run may use, in percent. */
export interface PlanShare {
  cli: PlanCli;
  limit: PlanLimit;
  percent: number;
}

/** What is left of one weekly limit now, in percent; null when the CLI gives no reading. */
export interface PlanRemainder {
  cli: PlanCli;
  limit: PlanLimit;
  remaining_percent: number | null;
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
}

export interface ToolEndPayload {
  id: string;
  tool: string;
  status: string;
  result?: unknown;
}

/** How long an approval lasts: this call only, or this tool for the rest of the chat. */
export type ApprovalScope = "once" | "conversation";

/** What the user picked besides yes or no: the scope, and a note with a decline. */
export interface ApprovalChoice {
  scope?: ApprovalScope;
  /** Tells the agent what to do instead; the backend keeps at most 500 characters. */
  note?: string;
}

export interface PendingApprovalPayload {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  /** True when "Allow for this chat" may cover this tool. */
  chat_rule?: boolean;
  /** The auto-review stopped this call; the user can approve it anyway. */
  auto_review?: { denied: true };
}

export interface ApprovalResolvedPayload {
  id: string;
  tool: string;
  approved: boolean;
  scope?: ApprovalScope;
  /** The note the user sent with a decline. */
  note?: string;
  /** The auto-review denied this call before the user decided. */
  auto_review_denied?: boolean;
}
