/**
 * Wizard v2 state: types, constants and pure helpers only.
 *
 * Four fixed steps (task, inputs, optimizer, metric) each own a slice. Editing
 * an earlier step never clears a later slice.
 */
import type {
  BlackboxBudget,
  BlackboxProposer,
  BlackboxShinkaSettings,
  ModelConfig,
  SplitFractions,
} from "@/shared/types/api";
import type { ExperienceLevel } from "@/features/experience";
import type { ExecutionBudget } from "@/shared/types/execution-budget";
import {
  optimizersFor,
  resolveOptimizer,
  type DataMode,
  type OptimizerCatalogResponse,
  type OptimizerChoice,
  type UnifiedCase,
} from "@/shared/types/unified-run";
import type { TokenSourceMode } from "@/features/billing";
import type { RepoHost, SandboxProviderCatalog } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { isSecretHost, MAX_SECRET_HOSTS, parseSecretHosts } from "@/shared/lib/secret-hosts";
import { cliReflects, type MetricCli } from "./run-cli";
import type { RunFloor } from "./run-floor";

export type WizardStepId = "task" | "inputs" | "optimizer" | "metric";
export const WIZARD_V2_STEPS: readonly WizardStepId[] = ["task", "inputs", "optimizer", "metric"];

export const DEFAULT_UNIFIED_SPLIT: Readonly<SplitFractions> = {
  train: 0.7,
  val: 0.15,
  test: 0.15,
};
const DEFAULT_METRIC_TIMEOUT_SECONDS = 60;

/**
 * A GitHub or GitLab repository the run optimizes. Empty
 * branch and commit mean the default branch's head; an empty setup command
 * is inferred by the server's setup check.
 */
export interface RepoDraft {
  /** The host that holds the repository; a draft saved before other hosts existed is GitHub. */
  provider?: RepoHost;
  repository: string;
  branch: string;
  commit: string;
  editablePaths: string[];
  setupCommand: string;
  /** True when the wizard created this repository through `POST /connectors/{host}/repos`. */
  createdBySkynet?: boolean;
  /** Environment variables the repository needs, each with the hosts it may go to. */
  secrets?: RepoSecretDraft[];
  /**
   * The absolute path of a folder on this computer that the run uses in place
   * of a repository (desktop app only). Set, even empty, it makes the draft a
   * local source; `provider`, `repository`, `branch` and `commit` are then unused.
   */
  localPath?: string;
  /** The names in the folder's root `.env` that are saved with another value (SKY-994); names only. */
  envClashes?: string[];
  /** The user's pick per clash: keep the saved value, or use the `.env` value. A run needs a pick for each. */
  envChoices?: Record<string, "keep" | "use">;
}

/** The `.env` clashes the user has not decided on yet. */
export function undecidedEnvClashes(repo: RepoDraft): string[] {
  return (repo.envClashes ?? []).filter((name) => !repo.envChoices?.[name]);
}

/** The `.env` clashes whose saved value the user chose to replace with the `.env` value. */
export function envReplaceNames(repo: RepoDraft): string[] {
  return (repo.envClashes ?? []).filter((name) => repo.envChoices?.[name] === "use");
}

/** Whether the draft runs on a folder of this computer, not on a hosted repository. */
export function isLocalRepo(repo: RepoDraft): boolean {
  return repo.localPath !== undefined;
}

/**
 * Make the draft a local folder source and drop every git field.
 *
 * Hardening, the metric step's file list and the run read the git fields, so
 * an old repository must not stay behind a folder (SKY-993).
 *
 * Args:
 *   repo: The current draft; its paths, setup command and secrets stay.
 *   path: The absolute folder path, or "" before the user picks one.
 *
 * Returns:
 *   The draft with the folder and no repository, host, branch or commit.
 */
export function withLocalFolder(repo: RepoDraft, path: string): RepoDraft {
  const { provider: _provider, envClashes, envChoices, ...rest } = repo;
  // Another folder has another `.env`, so its clashes and picks do not carry over.
  const env = repo.localPath === path ? { envClashes, envChoices } : {};
  return { ...rest, ...env, repository: "", branch: "", commit: "", createdBySkynet: false, localPath: path };
}

/**
 * The sandbox providers that run on this computer, the only boxes a local
 * folder may run in. The local server offers the one it is set to use
 * (`APP_LOCAL_SANDBOX_PROVIDER`, SKY-878).
 */
const LOCAL_SANDBOX_PROVIDERS: readonly string[] = ["docker", "apple_container"];

/**
 * One secret of a repository run (SKY-381 E52). `allowedHosts` is the text the
 * user typed; `parseAllowedHosts` turns it into the list the server takes.
 */
export interface RepoSecretDraft {
  name: string;
  value: string;
  allowedHosts: string;
  /** The setup check's fix message for this secret, shown on its row until the user edits it. */
  hostIssue?: string;
}

export const emptyRepoSecret = (): RepoSecretDraft => ({ name: "", value: "", allowedHosts: "" });

/** The whole repository, the editable paths a new repository run starts with. */
const WHOLE_REPOSITORY: readonly string[] = ["."];

export const emptyRepoDraft = (): RepoDraft => ({
  repository: "",
  branch: "",
  commit: "",
  editablePaths: [...WHOLE_REPOSITORY],
  setupCommand: "",
});

export interface TaskSlice {
  objective: string;
  background: string;
  /** The repository the run optimizes. */
  repo: RepoDraft;
  /** The repository the user named in the interview, searched until one is chosen. */
  repoQuery?: string;
  /** The interview's call on whether the run needs example data; unset means unknown. */
  needsData?: boolean;
}

export interface InputsSlice {
  mode: DataMode | null;
  cases: UnifiedCase[];
  stagedDatasetId: string | null;
  /** The library dataset the setup chat picked; the run sends it by reference. Unset in an older draft. */
  sourceDatasetId?: string | null;
  datasetLabel: string | null;
  columns: string[];
  sampleRows: Array<Record<string, unknown>>;
  rowCount: number;
  inputFields: string[];
  expectedField: string | null;
  split: SplitFractions;
  shuffle: boolean;
  rationale: string;
}

/**
 * How many rows the inputs hold. A staged or library dataset is a reference:
 * it can have no cases in the wizard, so its row count stands in for them.
 */
export function inputsRowCount(
  inputs: Pick<InputsSlice, "cases" | "stagedDatasetId" | "sourceDatasetId" | "rowCount">,
): number {
  if (inputs.cases.length > 0) return inputs.cases.length;
  return inputs.stagedDatasetId || inputs.sourceDatasetId ? inputs.rowCount : 0;
}

export type ModelRole = "taskModel" | "reflectionModel";
const MODEL_ROLES: readonly ModelRole[] = ["taskModel", "reflectionModel"];
const NOT_FOLLOWING: Record<ModelRole, boolean> = { taskModel: false, reflectionModel: false };

export interface OptimizerSlice {
  choice: OptimizerChoice;
  taskModel: ModelConfig | null;
  reflectionModel: ModelConfig | null;
  /** Roles nobody picked a model for; they move with the Settings defaults. */
  followsDefaults: Record<ModelRole, boolean>;
  extraReflectionModels: ModelConfig[];
  budget: BlackboxBudget;
  maxCostCents: number | null;
  budgetUncapped: boolean;
  /** "No limit" came from a This Mac run's default, not the user, so Remote clears it; unset in an older draft. */
  budgetUncappedForced?: boolean;
  /** The limit had a value once in this setup, so a reload still knows an empty limit was cleared; unset in an older draft. */
  limitSet?: boolean;
  proposer: BlackboxProposer;
  shinka: BlackboxShinkaSettings | null;
  /** The sandbox provider the user picked; null (or unset in an older draft) runs on the server default. */
  sandboxProvider?: string | null;
}

export interface WorkspaceSlice {
  /** `run.py`. */
  runCode: string;
  /** `metric.py`. */
  metricCode: string;
  metricModel: ModelConfig | null;
  /** Mac app only: the CLI the user picked for the metric's model calls; null or unset for no pick. */
  metricCli?: MetricCli | null;
  /** Every other workspace file, relative path to text (helpers `run.py` imports). */
  files: Record<string, string>;
  /**
   * The commit the setup agent read when it wrote the first draft file. The
   * run refuses the drafts when it would start from another commit.
   */
  filesBase?: string;
  /** The folder files the Mac setup agent's shell deleted; the run removes them (SKY-997). */
  deleted?: string[];
  metricTimeoutSeconds: number;
}

export interface MetaSlice {
  name: string;
  description: string;
  isPrivate: boolean;
  tokenSource: "managed" | "byok";
}

export interface WizardV2State {
  step: WizardStepId;
  furthestStep: WizardStepId;
  /** The user's experience level; it decides which steps show and how the Optimizer step looks. */
  level: ExperienceLevel;
  task: TaskSlice;
  inputs: InputsSlice;
  optimizer: OptimizerSlice;
  workspace: WorkspaceSlice;
  meta: MetaSlice;
}

// The default level mirrors DEFAULT_LEVEL; this module stays free of runtime
// imports so its tests load without the app's path aliases.
export function initialWizardV2State(
  level: ExperienceLevel = "expert",
  maxScorerRuns: number | null = null,
): WizardV2State {
  return {
    step: "task",
    furthestStep: "task",
    level,
    task: {
      objective: "",
      background: "",
      repo: emptyRepoDraft(),
    },
    inputs: {
      mode: "single",
      cases: [],
      stagedDatasetId: null,
      sourceDatasetId: null,
      datasetLabel: null,
      columns: [],
      sampleRows: [],
      rowCount: 0,
      inputFields: [],
      expectedField: null,
      split: { ...DEFAULT_UNIFIED_SPLIT },
      shuffle: true,
      rationale: "",
    },
    optimizer: {
      choice: "auto",
      taskModel: null,
      reflectionModel: null,
      followsDefaults: { taskModel: true, reflectionModel: true },
      extraReflectionModels: [],
      // No scorer-run cap unless Settings sets one: the spending limit stops the run (SKY-1032).
      budget: { max_scorer_runs: maxScorerRuns, max_iterations: null },
      maxCostCents: null,
      budgetUncapped: false,
      // DEFAULT_PROPOSER without the harness: a harness the user did not pick
      // would replace the repository's [proposer] entry (SKY-753).
      proposer: {
        max_candidates_per_iter: 3,
        ralph: true,
      },
      shinka: null,
      sandboxProvider: null,
    },
    workspace: {
      runCode: "",
      metricCode: "",
      metricModel: null,
      files: {},
      metricTimeoutSeconds: DEFAULT_METRIC_TIMEOUT_SECONDS,
    },
    meta: {
      name: "",
      description: "",
      isPrivate: true,
      tokenSource: "managed",
    },
  };
}

const hasModel = (config: ModelConfig | null): boolean => Boolean(config?.name.trim());

/**
 * The i18n key of what the task step still lacks, or null when Continue may
 * move on. There is no separate confirm: Continue is the confirmation.
 */
export function taskIssue(task: TaskSlice): string | null {
  return objectiveIssue(task) ?? repoTaskIssue(task.repo);
}

/** The issue of an empty or blank Objective: no run starts without one. */
export function objectiveIssue(task: Pick<TaskSlice, "objective">): string | null {
  return task.objective.trim() ? null : "submit.v2.task.issue.objective";
}

/** The task step's issue that the repository card shows: its own fields only. */
export function repoTaskIssue(repo: RepoDraft): string | null {
  return repoIssue(repo) ?? envClashIssue(repo) ?? secretsIssue(repo.secrets ?? []);
}

/** The issue of a local draft whose `.env` clashes are not all picked; no silent default (SKY-994). */
function envClashIssue(repo: RepoDraft): string | null {
  return isLocalRepo(repo) && undecidedEnvClashes(repo).length > 0 ? "submit.v2.repo.issue.env_clash" : null;
}

const REPO_NAME_PATTERN = /^[A-Za-z0-9_.-]{1,100}\/[A-Za-z0-9_.-]{1,100}$/;
// The server's REPO_PATH_PATTERN: a GitLab project can sit in nested subgroups.
const GITLAB_PATH_PATTERN = /^[A-Za-z0-9_.-]{1,255}(\/[A-Za-z0-9_.-]{1,255}){1,20}$/;

/** True when ``repository`` is a full path the host accepts: ``owner/name``, or GitLab's ``group/sub/name``. */
export function isRepoPath(repository: string, host: RepoHost = "github"): boolean {
  return (host === "gitlab" ? GITLAB_PATH_PATTERN : REPO_NAME_PATTERN).test(repository);
}
const COMMIT_SHA = /^[0-9a-f]{40}$/i;
// The server's REPO_SECRET_NAME_PATTERN (backend/core/models/blackbox.py); keep them in step.
const SECRET_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const MAX_SECRET_VALUE = 16384;
const MAX_SECRETS = 100;

/**
 * The allowed hosts as the server stores them: split on commas or spaces,
 * cleaned, in order, without repeats. A `re:` regex entry keeps its case.
 */
export function parseAllowedHosts(text: string): string[] {
  return parseSecretHosts(text);
}

/** What a repository secret still lacks, or null when the server takes it. */
function secretIssue(secret: RepoSecretDraft): string | null {
  if (!SECRET_NAME.test(secret.name.trim())) return "submit.v2.repo.issue.secret_name";
  if (!secret.value) return "submit.v2.repo.issue.secret_value";
  // The server counts code points, not UTF-16 units.
  if ([...secret.value].length > MAX_SECRET_VALUE) return "submit.v2.repo.issue.secret_value_long";
  const hosts = parseAllowedHosts(secret.allowedHosts);
  if (hosts.length > MAX_SECRET_HOSTS || !hosts.every(isSecretHost))
    return "submit.v2.repo.issue.secret_hosts";
  return null;
}

/**
 * What a repository target still lacks, or null when it can run. It leaves
 * out the secrets: their values are blank after a reload, and the file
 * browser and hardening need only the repository fields.
 */
export function repoIssue(repo: RepoDraft): string | null {
  if (isLocalRepo(repo)) {
    if (!repo.localPath?.trim()) return "submit.v2.repo.issue.local_path";
    if (!repo.editablePaths.some((path) => path.trim())) return "submit.v2.repo.issue.paths";
    return null;
  }
  if (!isRepoPath(repo.repository.trim(), repo.provider)) return "submit.v2.repo.issue.repository";
  if (repo.commit.trim() && !COMMIT_SHA.test(repo.commit.trim()))
    return "submit.v2.repo.issue.commit";
  if (!repo.editablePaths.some((path) => path.trim())) return "submit.v2.repo.issue.paths";
  return null;
}

/** What a repository run's secrets still lack, or null when the server takes them. */
function secretsIssue(secrets: RepoSecretDraft[]): string | null {
  if (secrets.length > MAX_SECRETS) return "submit.v2.repo.issue.secret_count";
  for (const secret of secrets) {
    const issue = secretIssue(secret);
    if (issue) return issue;
  }
  const names = secrets.map((secret) => secret.name.trim());
  if (new Set(names).size !== names.length) return "submit.v2.repo.issue.secret_duplicate";
  return null;
}

/**
 * Order agent-written keys so a branch applies after the repository it belongs to.
 *
 * Args:
 *   keys: The keys of one or more agent writes, in first-written order.
 *
 * Returns:
 *   The same keys, with ``repo_branch`` last when present.
 */
export function branchLast(keys: readonly string[]): string[] {
  if (!keys.includes("repo_branch")) return [...keys];
  return [...keys.filter((key) => key !== "repo_branch"), "repo_branch"];
}

/** The draft with another repository picked; a new repository starts from its default branch. */
export function withRepository(repo: RepoDraft, repository: string): RepoDraft {
  if (repo.repository === repository) return repo;
  // Another repository is not the one Skynet created, so the flag must not carry over.
  return { ...repo, repository, branch: "", commit: "", ...(repo.createdBySkynet ? { createdBySkynet: false } : {}) };
}

/** The draft on another branch; "" is the default branch. A pinned commit belongs to the old branch, so it goes. */
export function withBranch(repo: RepoDraft, branch: string): RepoDraft {
  if (repo.branch === branch && !repo.commit) return repo;
  return { ...repo, branch, commit: "" };
}

/** Whether two drafts name the same repository on the same provider, or the same folder. */
function sameRepository(before: RepoDraft, after: RepoDraft): boolean {
  if (isLocalRepo(before) || isLocalRepo(after))
    return isLocalRepo(before) && isLocalRepo(after) && before.localPath?.trim() === after.localPath?.trim();
  return (
    before.repository.trim() === after.repository.trim() &&
    (before.provider ?? "github") === (after.provider ?? "github")
  );
}

/** Whether a repository change moves the tree that the draft files were written against. */
function repoBaseMoved(before: RepoDraft, after: RepoDraft): boolean {
  return (
    !sameRepository(before, after) ||
    before.branch.trim() !== after.branch.trim() ||
    before.commit.trim() !== after.commit.trim()
  );
}

/** Whether a pinned commit names the commit the draft files were read at; a short SHA counts. */
function pinsDraftBase(commit: string, filesBase: string | undefined): boolean {
  const sha = commit.trim().toLowerCase();
  return !!filesBase && sha.length >= 7 && filesBase.toLowerCase().startsWith(sha);
}

/**
 * The state with one task patch merged. Another repository, branch or commit
 * drops the draft files: each is a whole-file copy of the old tree, and on
 * another tree it would undo that tree's changes. Pinning the commit the
 * drafts were read at keeps them. The repository card sends a typed branch
 * or commit only on blur, so typing does not drop them.
 */
export function withTaskPatch(state: WizardV2State, patch: Partial<TaskSlice>): WizardV2State {
  const task = { ...state.task, ...patch };
  const before = state.task.repo;
  const after = task.repo;
  if (
    (Object.keys(state.workspace.files).length === 0 && !state.workspace.deleted?.length) ||
    !repoBaseMoved(before, after) ||
    (sameRepository(before, after) && pinsDraftBase(after.commit, state.workspace.filesBase))
  )
    return { ...state, task };
  return {
    ...state,
    task,
    workspace: { ...state.workspace, files: {}, filesBase: undefined, deleted: undefined },
  };
}

/**
 * The repository fields of the state the setup agent reads, so the agent
 * knows which repository, or which folder, the run uses.
 *
 * Args:
 *   repo: The wizard's repository draft.
 *
 * Returns:
 *   `repository`, `repo_provider`, `repo_branch` and `repo_path`; a field the
 *   draft does not set is undefined.
 */
export function agentRepoFields(repo: RepoDraft): {
  repository: string | undefined;
  repo_provider: RepoHost | "local";
  repo_branch: string | undefined;
  repo_path: string | undefined;
} {
  if (isLocalRepo(repo))
    return {
      repository: undefined,
      repo_provider: "local",
      repo_branch: undefined,
      repo_path: repo.localPath?.trim() || undefined,
    };
  return {
    repository: repo.repository.trim() || undefined,
    repo_provider: repo.provider ?? "github",
    // The agent reads the tree the run starts from: the pinned commit, else the branch.
    repo_branch: repo.commit.trim() || repo.branch.trim() || undefined,
    repo_path: undefined,
  };
}

/** The app's last finished check that Skynet can reach a hosted repository. */
export interface RepoCheck {
  /** The `host:owner/name` the check was for (`repoCheckTarget`). */
  target: string;
  /**
   * False only when the host answered that the repository does not exist or
   * that Skynet may not read it (`repoCheckRefused`).
   */
  ok: boolean;
  /**
   * True when the check failed with no answer from the host (a rate limit, a
   * host error, a network drop). The run may go, but nothing verified the repository.
   */
  unchecked?: boolean;
}

/**
 * Whether a failed repository check is the host's clear answer that the
 * repository does not exist or that Skynet may not read it. Other failures
 * leave the repository not checked, so they do not hold the run: an unlinked
 * GitLab account (a run reads a public repository with no token,
 * SKY-568), a rate limit, a host error or a network drop.
 */
export function repoCheckRefused(err: unknown): boolean {
  const code = (err as { code?: unknown } | null)?.code;
  return code === "connectors.not_found" || code === "connectors.rejected";
}

/**
 * The `host:owner/name` that a hosted draft's check is for, or null when no
 * check runs: a local folder, or a name that `repoIssue` already holds.
 */
export function repoCheckTarget(repo: RepoDraft): string | null {
  if (isLocalRepo(repo)) return null;
  const repository = repo.repository.trim();
  const host = repo.provider ?? "github";
  return isRepoPath(repository, host) ? `${host}:${repository}` : null;
}

/**
 * The issue of a hosted repository whose check is not done or that the host
 * refused (`repoCheckRefused`), or null when it may run. A run on a repository
 * that does not exist, or that Skynet's access cannot see, fails only at the
 * start, so the task step holds. A check of another repository
 * (`check.target`) is stale and clears nothing.
 */
export function repoCheckIssue(repo: RepoDraft, check: RepoCheck | null): string | null {
  const target = repoCheckTarget(repo);
  if (!target) return null;
  if (!check || check.target !== target) return "submit.v2.repo.issue.checking";
  return check.ok ? null : "submit.v2.repo.issue.unverified";
}

/**
 * The repository check as the setup agent reads it. `repo_checked` names the
 * repository the status is for, so the server sees a status that the agent
 * made stale by picking another repository in the same turn.
 */
export function agentRepoCheckFields(
  repo: RepoDraft,
  check: RepoCheck | null,
): {
  repo_check: "checking" | "ok" | "unchecked" | "unverified" | undefined;
  repo_checked: string | undefined;
} {
  if (!repoCheckTarget(repo)) return { repo_check: undefined, repo_checked: undefined };
  const issue = repoCheckIssue(repo, check);
  return {
    repo_check:
      issue === null
        ? check?.unchecked
          ? "unchecked"
          : "ok"
        : issue === "submit.v2.repo.issue.unverified"
          ? "unverified"
          : "checking",
    repo_checked: repo.repository.trim(),
  };
}

/**
 * The sandbox providers a run of this draft may use. A local folder never
 * leaves this computer, so it keeps only the local boxes.
 *
 * Args:
 *   catalog: The provider list of the run's server.
 *   repo: The wizard's repository draft.
 *
 * Returns:
 *   The list unchanged for a hosted repository, else only the local box.
 */
export function sandboxCatalogForRepo(
  catalog: SandboxProviderCatalog,
  repo: RepoDraft,
): SandboxProviderCatalog {
  if (!isLocalRepo(repo)) return catalog;
  const providers = catalog.providers.filter((provider) => LOCAL_SANDBOX_PROVIDERS.includes(provider.id));
  const local = providers.some((provider) => provider.id === catalog.default_provider);
  return { providers, default_provider: local ? catalog.default_provider : (providers[0]?.id ?? "") };
}

/** Whether the models a repository run needs are set. */
export function optimizerModelsReady({ optimizer }: Pick<WizardV2State, "optimizer">): boolean {
  return hasModel(optimizer.reflectionModel) || cliReflects(optimizer.proposer, optimizer.choice);
}

/**
 * The steps the wizard walks. Guided skips the Optimizer step and runs on the
 * defaults, unless they can't run (`optimizerBlocked`: no default model, or a
 * choice that doesn't fit the task) or the user is on it, so nothing blocks
 * the run out of sight.
 */
export function wizardSteps(s: WizardV2State, optimizerBlocked: boolean): readonly WizardStepId[] {
  // A repository run is scored on the checkout itself, so it has an Inputs
  // step only when the interview found it scores one case at a time.
  const all = !s.task.needsData
    ? WIZARD_V2_STEPS.filter((step) => step !== "inputs")
    : WIZARD_V2_STEPS;
  if (s.level !== "guided" || optimizerBlocked || s.step === "optimizer") return all;
  return all.filter((step) => step !== "optimizer");
}

/**
 * The state after switching to `level`. Everything entered stays; when the
 * current step leaves the flow, the wizard moves on to the next step.
 */
export function withLevel(
  s: WizardV2State,
  level: ExperienceLevel,
  optimizerBlocked: boolean,
): WizardV2State {
  if (level === s.level) return s;
  const next = { ...s, level };
  // Laid out as if the user stood elsewhere, so the current step can drop out.
  const steps = wizardSteps({ ...next, step: "task" }, optimizerBlocked);
  if (steps.includes(s.step)) return next;
  const order = WIZARD_V2_STEPS.indexOf(s.step);
  const step = steps.find((id) => WIZARD_V2_STEPS.indexOf(id) > order) ?? s.step;
  const furthest =
    WIZARD_V2_STEPS.indexOf(step) > WIZARD_V2_STEPS.indexOf(s.furthestStep) ? step : s.furthestStep;
  return { ...next, step, furthestStep: furthest };
}

/**
 * The models the defaults name for each role: the Settings default, else the
 * catalog's pick: the best-value default for the task model, the strongest
 * model (else that default) for reflection. A role with neither is null.
 */
export function defaultModels(
  prefs: Record<ModelRole, ModelConfig | null>,
  catalogDefault: string | null | undefined,
  catalogStrongest?: string | null,
): Record<ModelRole, ModelConfig | null> {
  const pick = (
    pref: ModelConfig | null,
    automatic: string | null | undefined,
  ): ModelConfig | null => {
    if (pref && hasModel(pref)) return pref;
    return automatic ? { name: automatic, token_source: "managed" } : null;
  };
  return {
    taskModel: pick(prefs.taskModel, catalogDefault),
    reflectionModel: pick(prefs.reflectionModel, catalogStrongest || catalogDefault),
  };
}

const sameModel = (a: ModelConfig | null, b: ModelConfig | null): boolean =>
  JSON.stringify(a) === JSON.stringify(b);

/**
 * The optimizer with every role that still follows the defaults set to
 * them. A role someone picked keeps its model, and a role the defaults can't
 * name yet keeps what it has. Returns the same object when nothing changes.
 */
export function withDefaultModels(
  optimizer: OptimizerSlice,
  defaults: Record<ModelRole, ModelConfig | null>,
): OptimizerSlice {
  let next = optimizer;
  for (const role of MODEL_ROLES) {
    const model = defaults[role];
    // A setup kept from before roles were tracked has no flags; it keeps its models.
    if (!optimizer.followsDefaults?.[role] || !model || sameModel(optimizer[role], model)) continue;
    next = { ...next, [role]: model };
  }
  return next;
}

/**
 * The optimizer after a patch. A model role the patch writes was picked (by
 * the user, the setup agent or a cloned run), so it stops following the
 * defaults, unless the patch says that it still does.
 */
export function withOptimizerPatch(
  optimizer: OptimizerSlice,
  patch: Partial<OptimizerSlice>,
): OptimizerSlice {
  const picked = MODEL_ROLES.filter((role) => role in patch);
  if (picked.length === 0) return { ...optimizer, ...patch };
  const follows = { ...NOT_FOLLOWING, ...optimizer.followsDefaults };
  for (const role of picked) follows[role] = false;
  return { ...optimizer, ...patch, followsDefaults: { ...follows, ...patch.followsDefaults } };
}

/**
 * The engine a new wizard switches to once its task and inputs are known: the
 * Settings default, when it fits them. Null when it doesn't, when the default
 * is Auto, or when the choice already moved off Auto.
 */
export function presetEngine(
  choice: OptimizerChoice,
  engine: OptimizerChoice,
): OptimizerChoice | null {
  if (choice !== "auto" || engine === "auto") return null;
  return optimizersFor().includes(engine) ? engine : null;
}

/* ── Workspace files ─────────────────────────────────────────────────── */

/** The two files every workspace has; their text is `runCode` / `metricCode`. */
export const RUN_FILE = "run.py";
export const METRIC_FILE = "metric.py";
const FIXED_FILES: readonly string[] = [RUN_FILE, METRIC_FILE];

// Mirror backend/core/models/unified.py so a bad name is caught as it is typed.
const WORKSPACE_FILE_MAX_COUNT = 20;
const WORKSPACE_PATH_MAX_CHARS = 120;
const WORKSPACE_PATH_MAX_DEPTH = 4;
const WORKSPACE_FILE_SUFFIXES: readonly string[] = [
  ".py",
  ".txt",
  ".md",
  ".json",
  ".yaml",
  ".yml",
  ".csv",
  ".toml",
  ".ini",
  ".cfg",
];
const PATH_SEGMENT = /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const RESERVED_TOP_LEVEL = new Set([RUN_FILE, METRIC_FILE, "openascent", "openascent.py"]);

/**
 * Why a path cannot name a new extra file, as an i18n key, or null when it
 * can: relative, `/` between folders, no `..` or hidden parts, a Python or
 * text suffix, not a fixed file, and not already taken by a file or folder.
 */
export function workspacePathIssue(
  path: string,
  files: Readonly<Record<string, string>>,
): string | null {
  if (!path || path.length > WORKSPACE_PATH_MAX_CHARS) return "submit.v2.metric.files.error.length";
  if (path.startsWith("/") || path.includes("\\") || path.includes(":"))
    return "submit.v2.metric.files.error.relative";
  const segments = path.split("/");
  if (segments.length > WORKSPACE_PATH_MAX_DEPTH) return "submit.v2.metric.files.error.depth";
  if (segments.some((seg) => seg === "." || seg === ".." || !PATH_SEGMENT.test(seg)))
    return "submit.v2.metric.files.error.chars";
  if (RESERVED_TOP_LEVEL.has(segments[0] ?? "")) return "submit.v2.metric.files.error.reserved";
  if (!WORKSPACE_FILE_SUFFIXES.some((suffix) => path.endsWith(suffix)))
    return "submit.v2.metric.files.error.suffix";
  if (path in files) return "submit.v2.metric.files.error.exists";
  const taken = Object.keys(files);
  if (taken.some((other) => other.startsWith(`${path}/`) || path.startsWith(`${other}/`)))
    return "submit.v2.metric.files.error.exists";
  if (taken.length >= WORKSPACE_FILE_MAX_COUNT) return "submit.v2.metric.files.error.count";
  return null;
}

/** The patch that writes one file, creating an extra file that does not exist yet. */
export function writeWorkspaceFile(
  ws: Pick<WorkspaceSlice, "files" | "deleted">,
  path: string,
  text: string,
): Partial<WorkspaceSlice> {
  if (path === RUN_FILE) return { runCode: text };
  if (path === METRIC_FILE) return { metricCode: text };
  const files = { ...ws.files, [path]: text };
  // A written file is no longer deleted.
  return ws.deleted?.includes(path)
    ? { files, deleted: ws.deleted.filter((other) => other !== path) }
    : { files };
}

/** The patch that deletes one extra file; run.py and metric.py are never deleted. */
export function deleteWorkspaceFile(
  ws: Pick<WorkspaceSlice, "files" | "deleted">,
  path: string,
): Partial<WorkspaceSlice> | null {
  if (FIXED_FILES.includes(path) || !(path in ws.files)) return null;
  const files = { ...ws.files };
  delete files[path];
  // With no draft left, the next draft records the commit it is read at.
  return Object.keys(files).length === 0 && !ws.deleted?.length
    ? { files, filesBase: undefined }
    : { files };
}

/**
 * The contract file's proposer command when it is the run's proposer (SKY-771).
 *
 * A single AutoResearch, GEPA, Best-of-N or ShinkaEvolve run gives the file's
 * command to its harness step. An Auto run takes none until SKY-1097 (Auto lanes).
 *
 * Args:
 *   proposer: The wizard's proposer settings.
 *   proposerCommand: The `[proposer] entry` command from the contract check.
 *   choice: The run's optimizer choice.
 *
 * Returns:
 *   The command while the engine runs it and the user picked no built-in agent,
 *   else null: a picked agent replaces the file's command (SKY-753).
 */
export function fileProposerCommand(
  proposer: BlackboxProposer,
  proposerCommand: readonly string[] | null,
  choice: OptimizerChoice,
): readonly string[] | null {
  if (!FILE_PROPOSER_OPTIMIZERS.has(resolveOptimizer(choice))) return null;
  // A run on the user's CLI replaces the file's command too, and names no harness.
  if (proposer.harness || proposer.subscription_cli || !proposerCommand?.length) return null;
  return proposerCommand;
}

const FILE_PROPOSER_OPTIMIZERS: ReadonlySet<string> = new Set([
  "autoresearch",
  "gepa",
  "best_of_n",
  "shinka_evolve",
]);

export interface WizardV2Context {
  state: WizardV2State;
  goTo(step: WizardStepId): void;
  goNext(): void;
  goPrev(): void;
  /** The steps this wizard walks, in order; Guided leaves the Optimizer step out. */
  steps: readonly WizardStepId[];
  canEnter(step: WizardStepId): boolean;
  /** An i18n key describing what blocks the step; never auto-resets anything. */
  stepIssue(step: WizardStepId): string | null;
  patchTask(p: Partial<TaskSlice>): void;
  patchInputs(p: Partial<InputsSlice>): void;
  patchOptimizer(p: Partial<OptimizerSlice>): void;
  patchWorkspace(p: Partial<WorkspaceSlice>): void;
  /** Write one workspace file (creating an extra one), or delete an extra one with null. */
  setWorkspaceFile(path: string, text: string | null): void;
  patchMeta(p: Partial<MetaSlice>): void;
  resolvedOptimizer: string | null;
  optimizerCatalog: OptimizerCatalogResponse | null;
  optimizerCatalogLoading: boolean;
  /** An i18n key or the exact error text. */
  runBlockedReason: string | null;
  /** The last agent write tick the form holds (`ScreenNavigator.pulse`). */
  appliedPulse: number;
  /** The app's last finished check that Skynet can reach the hosted repository (`repoCheckIssue`). */
  repoCheck: RepoCheck | null;
  /**
   * The command that the run's ascent.toml names in `[metric] entry`, from
   * the server's contract check; null for a Python entry, no entry, or no
   * answer yet. A command needs no metric.py (SKY-770).
   */
  metricCommand: readonly string[] | null;
  /**
   * The command that the run's ascent.toml names in `[proposer] entry`, from
   * the same contract check; null for no entry or no answer yet (SKY-771).
   */
  proposerCommand: readonly string[] | null;
  /** The wizard's execution budget, created on first use. */
  ensureBudget(): Promise<ExecutionBudget>;
  submit(): Promise<void>;
  submitting: boolean;
  // TotalBudgetCard BudgetContext fields.
  /** The least the spending limit can be; null until the server's box hold loads. */
  runFloor: RunFloor | null;
  /** Every model's one-call hold has loaded (or failed to), so the floor is final. */
  costSettled: boolean;
  /** Who pays the run's model tokens. */
  tokenSource: TokenSourceMode;
  maxCostCents: number | null;
  setMaxCostCents(v: number | null): void;
  /** Set the limit without counting it as an edit: the card's default fill. */
  fillMaxCostCents?(v: number | null): void;
  budgetUncapped: boolean;
  setBudgetUncapped(v: boolean): void;
  /** The account balance that funds the run, in cents; null while it has not loaded. */
  balanceCents: number | null;
  /**
   * The run runs on This Mac. Its limit is the API value of its model calls:
   * the user's own plan pays, so Skynet charges nothing and checks no balance.
   */
  localRun: boolean;
  /** Where the run starts: the web only when the Mac is linked and the user chose it. */
  runSource: ApiSource;
  /** The user's own CLI answers every model call, so the run has nothing to limit in money. */
  noApiModels: boolean;
  /** Guided users get the plainer `<key>.guided` copy where it exists. */
  guided: boolean;
}
