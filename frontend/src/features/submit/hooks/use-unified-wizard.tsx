"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";

import { pulseKeysAfter, useWizardStateOptional } from "@/features/agent-panel";
import { useConnectors } from "@/features/connectors";
import { useBalance, usePricingTerms } from "@/features/billing";
import {
  useExperienceLevel,
  useExperienceOptional,
  type ExperienceLevel,
} from "@/features/experience";
import { syncPushSubscription } from "@/features/notifications";
import { readPref, useUserPrefs } from "@/features/settings";
import {
  getJob,
  getOptimizationPayload,
  getOptimizerCatalog,
  getLatestHardeningJob,
  checkAscentToml,
  hostedRunsAvailable,
  webPicked,
  ApiError,
  isInsufficientFundsError,
  isStorageQuotaError,
  setupDraftApi,
  submitRepoRun,
  importLocalEnvSecrets,
  listGithubBranches,
  listSavedSecrets,
  SAVED_SECRETS_CHANGED_EVENT,
  REPO_HOST_NAMES,
  type RepoHost,
  type SavedSecret,
} from "@/shared/lib/api";
import { runHref, type ApiSource } from "@/shared/lib/api-route";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { requestSandboxProvider, type SandboxProviders } from "@/shared/lib/sandbox-provider";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { SETUP_SUBMITTED_EVENT } from "@/shared/lib/setup-draft";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { getActiveMessages } from "@/shared/lib/runtime-messages";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import type { BlackboxRunRequest, ModelConfig } from "@/shared/types/api";
import { resolveOptimizer, type OptimizerCatalogResponse } from "@/shared/types/unified-run";
import type { ColumnRole } from "@/shared/ui/column-role-row";
import { SUBMIT_SPLASH_HOLD_MS } from "@/shared/ui/submit-splash-overlay";

import { runAboveBalanceMessage } from "../components/TotalBudgetCard";
import { emptyModelConfig } from "../constants";
import {
  chosenLimit,
  followDefaultLimit,
  limitCleared as isLimitCleared,
  localRunUncapped,
  limitAboveBalance,
  restoreSavedLimit,
  runBalance,
} from "../lib/budget-limit";
import { cloneToSlices, withoutRemovedProposerFields } from "../lib/clone-payload";
import {
  cliReflects,
  metricOnCli,
  runMetricModel,
  runOptimizer,
  withoutCliFields,
  withoutCliHarness,
} from "../lib/run-cli";
import { shortfallToast } from "../components/v2/shortfall-toast";
import { unlinkedRepoHost } from "../components/v2/RepoTargetCard";
import {
  aggregateTokenSource,
  callHoldKey,
  metricModelUnpriced,
  runFloor as computeRunFloor,
  runModels,
  startingLimitCents,
} from "../lib/run-floor";
import {
  inputsFromRoles,
  inputsWithRoles,
  rolesFromFields,
  stagedDatasetRoles,
  rowsToCases,
  singleInputCase,
  type Row,
} from "../lib/inputs-mode";
import { gateReasons, secretHostIssues, withSecretHostIssues } from "../lib/gate-reasons";
import {
  contractText,
  envSecretClashesState,
  envSubmitFailure,
  withEnvClashes,
  finishedHardeningJobId,
  repoRunRequest,
  withLocalEnvImport,
} from "../lib/repo-run";
import {
  WIZARD_HARDENING_KEY,
  WIZARD_SESSION_KEY,
  WIZARD_VIEW_KEYS,
  claimWizardView,
  readSessionValue,
} from "../lib/session-state";
import { scorerCallsModel, withScorerImports } from "../lib/scorer-dependencies";
import { withAgentDraftPrefs, type LockView } from "../lib/setup-draft-sync";
import { computeStepIssue, runBlockedReason as blockedReason } from "../lib/step-issue";
import { canEnterStep, canMoveForward } from "../lib/wizard-steps";
import { createStepViewTracker } from "../lib/wizard-telemetry";
import {
  WIZARD_V2_STEPS,
  agentRepoCheckFields,
  agentRepoFields,
  defaultModels,
  deleteWorkspaceFile,
  initialWizardV2State,
  inputsRowCount,
  isLocalRepo,
  presetEngine,
  repoCheckRefused,
  repoCheckTarget,
  sandboxCatalogForRepo,
  branchLast,
  withBranch,
  withRepository,
  withTaskPatch,
  type InputsSlice,
  type MetaSlice,
  type OptimizerSlice,
  type RepoCheck,
  type TaskSlice,
  type WizardStepId,
  type WizardV2Context,
  type WizardV2State,
  type WorkspaceSlice,
  wizardSteps,
  withDefaultModels,
  withLevel,
  withOptimizerPatch,
  writeWorkspaceFile,
  type ModelRole,
} from "../lib/wizard-v2";
import { useAgentPulse, useChatDraft } from "./use-chat-draft";
import { useExecutionBudget } from "./use-execution-budget";
import { useRepoSetupFiles } from "./use-repo-setup-files";
import { loadStagedRows, tableRows } from "./use-inputs-data";
import { useModelCallHolds, useModelCatalog, useSandboxProviders } from "./use-submit-wizard-data";

// A repository run's ascent.toml; the coding agent writes it into the draft (SKY-184).
const ASCENT_TOML = "ascent.toml";
// The contract check waits this long after the last edit, so typing sends one check.
const CONTRACT_CHECK_DELAY_MS = 400;
// A stalled check must not hold a launch for ever; UnifiedWizard's setup check uses the same limit.
const CONTRACT_CHECK_TIMEOUT_MS = 15_000;

/** The commands that the contract check found in one contract text. */
interface CheckedContract {
  text: string;
  command: readonly string[] | null;
  proposer: readonly string[] | null;
}

/**
 * Check a contract text, with a time limit.
 *
 * Args:
 *   text: The ascent.toml text.
 *   signal: Stops the check when the text changes or the screen goes.
 *
 * Returns:
 *   The text's metric and proposer commands, with none when the check failed
 *   or took too long, or null when the caller stopped the check.
 */
async function checkContract(text: string, signal: AbortSignal): Promise<CheckedContract | null> {
  const limit = new AbortController();
  const stop = () => limit.abort();
  signal.addEventListener("abort", stop);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timedOut = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      limit.abort();
      reject(new Error("timeout"));
    }, CONTRACT_CHECK_TIMEOUT_MS);
  });
  try {
    const result = await Promise.race([checkAscentToml(text, limit.signal), timedOut]);
    if (signal.aborted) return null;
    const command = result.ok ? (result.metric_command ?? null) : null;
    const proposer = result.ok ? (result.proposer_command ?? null) : null;
    return {
      text,
      command: command?.length ? command : null,
      proposer: proposer?.length ? proposer : null,
    };
  } catch {
    // With no answer the wizard asks for metric.py, as for a contract with no command.
    return signal.aborted ? null : { text, command: null, proposer: null };
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", stop);
  }
}

/**
 * Decide what a launch that waits for the contract check does now.
 *
 * Args:
 *   held: The contract text when the user pressed Run, or null with no launch.
 *   contract: The contract text now.
 *   pending: The check of the text now has not answered yet.
 *
 * Returns:
 *   "launch" once the text the user ran is checked, "cancel" when the text
 *   changed after Run, "wait" while the check runs, else "none".
 */
function heldLaunchStep(
  held: string | null,
  contract: string,
  pending: boolean,
): "none" | "wait" | "launch" | "cancel" {
  if (held === null) return "none";
  if (held !== contract) return "cancel";
  return pending ? "wait" : "launch";
}
/** The draft's repository files other than ascent.toml, or undefined when there are none. */
function otherFiles(files: Readonly<Record<string, string>>): Record<string, string> | undefined {
  const rest = Object.entries(files).filter(([path]) => path !== ASCENT_TOML);
  return rest.length > 0 ? Object.fromEntries(rest) : undefined;
}

function isTextMap(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Whether two path-to-text maps hold the same files, in any key order. */
function sameTextMap(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every((k) => a[k] === b[k]);
}

export type SubmitPhase = "idle" | "sending" | "splash" | "done";

/** The chat's setup draft as the page sees it: who may edit, and a newer draft elsewhere. */
export interface SetupDraftStatus {
  /** Who may edit now; null before the first lock call, or when the setup has no chat yet. */
  lock: LockView | null;
  /** The agent writes the setup now, so the fields wait. */
  agentWriting: boolean;
  /** Another tab or the agent saved a newer draft; saves wait for `reload`. */
  conflict: boolean;
  /** The chat's draft has not loaded yet; the page tries again until it does. */
  syncing: boolean;
  /** Saves failed and stopped trying; the next change tries again. */
  saveFailed: boolean;
  /** The server holds a draft for this chat; false with no chat. */
  stored: boolean;
  /** Read the newer draft and keep the fields the user changed since the last save. */
  reload: () => void;
  /** Move the edit lease from another tab to this one. */
  takeOver: () => void;
}

/** The shell's view of the wizard: the shared context plus what only the frame draws. */
export interface WizardV2Shell extends WizardV2Context {
  submitPhase: SubmitPhase;
  /** The setup came back from the chat's saved draft. */
  restored: boolean;
  /** The chat's draft: the edit lease and a newer draft elsewhere. */
  draft: SetupDraftStatus;
  /** A `?clone=` source run is still loading into the setup. */
  cloneLoading: boolean;
  /** A linked Mac may start the run on the web instead of on the Mac. */
  hostedChoice: boolean;
  /** The user's choice; it stays Web when the link drops, so a Web run never starts on the Mac. */
  runOn: ApiSource;
  setRunOn: (source: ApiSource) => void;
  /** Why this setup cannot run on the web; null when it can, or when it runs on the Mac. */
  hostedBlock: MessageKey | null;
  /** Load the hosted optimizer catalog again after a failed load. */
  retryHostedCatalog: () => void;
  /** The sandbox providers of the server in `runSource`. */
  sandboxProviders: SandboxProviders;
  /** The user cleared a capped run's spending limit (`limitCleared`). */
  limitCleared: boolean;
}

type HostedCatalogState = "ready" | "loading" | "failed";

/**
 * Why a setup cannot start on the web from the Mac app, or null when it can.
 * The run is judged on hosted's own catalog, and nothing that lives only on
 * this Mac may go with it. The proposer and dataset come from the request
 * itself, so the check matches what is sent.
 */
export function hostedRunBlock({
  request,
  linked,
  catalog,
}: {
  request: BlackboxRunRequest | null;
  linked: boolean;
  catalog: HostedCatalogState;
}): MessageKey | null {
  if (!linked) return "submit.v2.run_on.blocked.unlinked";
  if (catalog === "failed") return "submit.v2.run_on.blocked.catalog_failed";
  if (catalog === "loading") return "submit.v2.run_on.blocked.catalog_loading";
  if (!request) return null;
  // A library dataset id, like a staged one, names a row on this Mac's server only.
  if (request.staged_dataset_id || request.source_dataset_id)
    return "submit.v2.run_on.blocked.staged_data";
  return null;
}

type SliceName = "task" | "inputs" | "optimizer" | "workspace" | "meta";

type Action =
  // The chat's saved draft replaces the whole setup.
  | { type: "load"; state: WizardV2State }
  | { type: "patch"; slice: SliceName; patch: object }
  // A file write reads the files it lands in from the state it reduces, so
  // writes to two files streamed in one tick both survive.
  | { type: "file"; path: string; text: string | null }
  | { type: "go"; step: WizardStepId }
  | { type: "level"; level: ExperienceLevel; optimizerBlocked: boolean }
  | { type: "defaultModels"; models: Record<ModelRole, ModelConfig | null> }
  // Applied to the state it reduces, not a copy from the submit click.
  | { type: "secretHostIssues"; issues: Record<string, string> }
  | { type: "envClashes"; names: string[] };

const stepIndex = (step: WizardStepId) => WIZARD_V2_STEPS.indexOf(step);

// Every patch merges into exactly one slice: editing an earlier step never
// clears a later one.
function reducer(state: WizardV2State, action: Action): WizardV2State {
  if (action.type === "load") return action.state;
  if (action.type === "go") {
    const furthest =
      stepIndex(action.step) > stepIndex(state.furthestStep) ? action.step : state.furthestStep;
    if (action.step === state.step && furthest === state.furthestStep) return state;
    return { ...state, step: action.step, furthestStep: furthest };
  }
  if (action.type === "level") return withLevel(state, action.level, action.optimizerBlocked);
  if (action.type === "file") {
    const patch =
      action.text === null
        ? deleteWorkspaceFile(state.workspace, action.path)
        : writeWorkspaceFile(state.workspace, action.path, action.text);
    return patch ? { ...state, workspace: { ...state.workspace, ...patch } } : state;
  }
  if (action.type === "defaultModels") {
    const optimizer = withDefaultModels(state.optimizer, action.models);
    return optimizer === state.optimizer ? state : { ...state, optimizer };
  }
  if (action.type === "secretHostIssues") {
    const task = withSecretHostIssues(state.task, action.issues);
    return task === state.task ? state : { ...state, task };
  }
  if (action.type === "envClashes") {
    const repo = withEnvClashes(state.task.repo, action.names);
    return repo === state.task.repo ? state : { ...state, task: { ...state.task, repo } };
  }
  if (action.slice === "optimizer") {
    return { ...state, optimizer: withOptimizerPatch(state.optimizer, action.patch) };
  }
  if (action.slice === "task") return withTaskPatch(state, action.patch);
  return { ...state, [action.slice]: { ...state[action.slice], ...action.patch } };
}

/** A wizard string, or exact contract text passed through untouched. */
export function v2Text(keyOrText: string, guided: boolean): string {
  const messages = getActiveMessages() as Record<string, string | undefined>;
  if (!keyOrText.startsWith("submit.")) return keyOrText;
  const guidedKey = `${keyOrText}.guided`;
  return msg((guided && messages[guidedKey] ? guidedKey : keyOrText) as MessageKey);
}

// Same session key and event the agent panel hands a staged dataset over with.
const STAGED_HANDOFF_KEY = "wizard:staged-dataset";
const STAGED_HANDOFF_EVENT = "wizard:dataset-staged";
const SAMPLE_ROWS = 5;

/**
 * Inputs for a table handed over from elsewhere. Roles the user confirmed in
 * the agent panel decide the inputs and the Output; without an Output every
 * column is an input until inference refines it.
 */
export function inputsFromRows(
  rows: Row[],
  columns: string[],
  label: string | null,
  stagedId: string | null,
  roles: Record<string, ColumnRole> | null,
): Partial<InputsSlice> {
  const table = {
    datasetLabel: label,
    stagedDatasetId: stagedId,
    sourceDatasetId: null,
    columns,
    sampleRows: rows.slice(0, SAMPLE_ROWS),
    rowCount: rows.length,
    rationale: "",
  };
  if (roles && columns.some((c) => roles[c] === "output")) {
    return { ...table, ...inputsFromRoles(columns, roles, rows) };
  }
  const pairs = rows.length > 1;
  return {
    ...table,
    mode: pairs ? "pairs" : "single",
    inputFields: columns,
    expectedField: null,
    cases: pairs ? rowsToCases(rows, columns, null) : rows[0] ? [singleInputCase(rows[0])] : [],
  };
}

/**
 * Inputs for a library dataset the setup chat picked. The run sends only its
 * id, so no rows load.
 *
 * Args:
 *   detail: The handoff, with `source_dataset_id`, `name`, `columns`,
 *     `column_roles` and `row_count`.
 *
 * Returns:
 *   The inputs, or null when the handoff names no library dataset.
 */
export function libraryPickInputs(detail: Record<string, unknown>): Partial<InputsSlice> | null {
  const id = detail.source_dataset_id;
  if (typeof id !== "string" || !id) return null;
  const columns = Array.isArray(detail.columns)
    ? detail.columns.filter((c): c is string => typeof c === "string")
    : [];
  const saved = (detail.column_roles ?? {}) as Record<string, unknown>;
  // As in the agent panel: saved roles count only with an input and an
  // Output; else no column has a role until the agent sets them.
  const complete =
    columns.some((c) => saved[c] === "input") && columns.some((c) => saved[c] === "output");
  const roles: Record<string, ColumnRole> = {};
  for (const c of columns) {
    const role = saved[c];
    roles[c] = complete && (role === "input" || role === "output") ? role : "ignore";
  }
  return {
    sourceDatasetId: id,
    stagedDatasetId: null,
    datasetLabel: typeof detail.name === "string" ? detail.name : null,
    columns,
    sampleRows: [],
    rowCount: typeof detail.row_count === "number" ? detail.row_count : 0,
    rationale: "",
    ...inputsFromRoles(columns, roles, []),
  };
}

/**
 * Take a library pick that the setup chat handed over. The wizard's own state
 * holds the pick from now on, so the session key goes: kept, it would put the
 * pick into a later setup that the user never gave it.
 *
 * Args:
 *   detail: The handoff detail.
 *
 * Returns:
 *   The inputs, or null when the handoff names no library dataset.
 */
export function takeLibraryPick(detail: Record<string, unknown>): Partial<InputsSlice> | null {
  const picked = libraryPickInputs(detail);
  if (picked) {
    try {
      window.sessionStorage.removeItem(STAGED_HANDOFF_KEY);
    } catch {}
  }
  return picked;
}

function forgetWizardSession() {
  try {
    for (const key of [WIZARD_SESSION_KEY, ...WIZARD_VIEW_KEYS])
      window.sessionStorage.removeItem(key);
  } catch {}
}

const Ctx = createContext<WizardV2Shell | null>(null);

/** What `useLocalRunLimit` reads from the wizard, and the setters it writes with. */
export interface LocalRunLimitInput {
  localRun: boolean;
  restored: boolean;
  slicedUncapped: boolean;
  uncappedForced: boolean;
  slicedLimit: number | null;
  startingLimit: number;
  limitSeen: boolean;
  limitSet: boolean;
  setMaxCostCents: (value: number | null) => void;
  setBudgetUncapped: (value: boolean) => void;
  patchOptimizer: (patch: Partial<OptimizerSlice>) => void;
}

/**
 * Keep the run's spending limit right for where it runs (SKY-1144).
 *
 * A This Mac run bills the user's own plan, so Skynet checks no balance and a
 * new run starts at "No limit"; the user can still set a limit at API value.
 * A switch back to Remote gives back the limit the default took, and keeps a
 * "No limit" the user chose.
 *
 * Args:
 *   input: The wizard's limit state and its setters.
 *
 * Returns:
 *   The user's "No limit" choice, the clone's and the agent's limit writes,
 *   and the mark that a saved setup loaded.
 */
export function useLocalRunLimit({
  localRun,
  restored,
  slicedUncapped,
  uncappedForced,
  slicedLimit,
  startingLimit,
  limitSeen,
  limitSet,
  setMaxCostCents,
  setBudgetUncapped,
  patchOptimizer,
}: LocalRunLimitInput) {
  // A restored setup keeps its saved choice; only a new one, or a move to
  // This Mac, gets the default.
  const wasLocalRef = useRef(restored ? localRun : false);
  const writtenLimitRef = useRef<number | null>(null);
  // A clone has no restored setup, so the default runs before the clone's
  // limit lands; a limit a clone or the agent wrote holds against it.
  const limitChosenRef = useRef(false);
  // The clone's write runs in a mount-time effect, so it reads where the run is from here.
  const localRunRef = useRef(localRun);
  useEffect(() => {
    localRunRef.current = localRun;
  }, [localRun]);
  // limitSeen starts false on a reload, so the setup keeps it for the next page load.
  useEffect(() => {
    if (limitSeen && !limitSet) patchOptimizer({ limitSet: true });
  }, [limitSeen, limitSet, patchOptimizer]);
  useEffect(() => {
    const entered = localRun && !wasLocalRef.current;
    wasLocalRef.current = localRun;
    const next = localRunUncapped(
      localRun,
      entered,
      slicedUncapped,
      uncappedForced,
      slicedLimit,
      startingLimit,
      limitSeen || limitSet,
      limitChosenRef.current,
    );
    if (!next) {
      const follow = followDefaultLimit(
        writtenLimitRef.current,
        slicedLimit,
        startingLimit,
        slicedUncapped,
      );
      writtenLimitRef.current = follow.written;
      if (follow.limit != null) setMaxCostCents(follow.limit);
      return;
    }
    if (next.limit != null) {
      writtenLimitRef.current = next.limit;
      setMaxCostCents(next.limit);
    }
    if (next.uncapped !== slicedUncapped) setBudgetUncapped(next.uncapped);
    patchOptimizer({ budgetUncappedForced: next.forced });
  }, [
    localRun,
    slicedUncapped,
    uncappedForced,
    slicedLimit,
    startingLimit,
    limitSeen,
    limitSet,
    setBudgetUncapped,
    patchOptimizer,
    setMaxCostCents,
  ]);
  // The user's own choice: a "No limit" the default set is no longer forced.
  const chooseBudgetUncapped = useCallback(
    (value: boolean) => {
      setBudgetUncapped(value);
      patchOptimizer({ budgetUncappedForced: false });
    },
    [setBudgetUncapped, patchOptimizer],
  );
  // A limit a clone or the agent writes, with the "No limit" it carries.
  const writeChosenLimit = useCallback(
    (cents: number | null) => {
      const choice = chosenLimit(cents);
      limitChosenRef.current = true;
      setMaxCostCents(cents);
      setBudgetUncapped(choice.uncapped);
      patchOptimizer({ budgetUncappedForced: choice.forced });
    },
    [setMaxCostCents, setBudgetUncapped, patchOptimizer],
  );
  // The limit a run enforces is the server budget's; the slice alone is only
  // its mirror. A clone's "No limit" counts as a choice only on This Mac, the
  // one place a run starts at "No limit", the same as the agent's. A clone
  // with no limit in its payload writes nothing.
  const writeCloneLimit = useCallback(
    (cents: number | null | undefined) => {
      if (cents === undefined) return;
      if (cents != null || localRunRef.current) writeChosenLimit(cents);
    },
    [writeChosenLimit],
  );
  // Only a This Mac run starts at "No limit", so only there does the agent's
  // limit also set the "No limit" choice.
  const writeAgentLimit = useCallback(
    (cents: number | null) => {
      if (localRunRef.current) writeChosenLimit(cents);
      else setMaxCostCents(cents);
    },
    [writeChosenLimit, setMaxCostCents],
  );
  // A loaded draft holds its own choice: like a restored setup, it counts as
  // already where it runs, so only a later move to This Mac gets the default.
  const markRestored = useCallback(() => {
    wasLocalRef.current = localRunRef.current;
  }, []);
  return { chooseBudgetUncapped, writeCloneLimit, writeAgentLimit, markRestored };
}

/**
 * Holds the one wizard's state, its navigation rules and the submit flow. A
 * chat's setup lives on the server as the chat's draft (SKY-1148); the page
 * keeps no copy in the browser.
 */
export function WizardV2Provider({
  accountId,
  conversationId = null,
  cloneId,
  children,
}: {
  accountId: string;
  /** The chat that owns the setup; null keeps it in memory until the chat exists. */
  conversationId?: string | null;
  /** The run to copy into the setup; undefined reads `?clone=` from the address. */
  cloneId?: string | null;
  children: ReactNode;
}) {
  const level = useExperienceLevel();
  const levelLoaded = useExperienceOptional()?.loaded ?? true;
  const searchParams = useSearchParams();
  const cloneFrom = cloneId !== undefined ? cloneId : searchParams.get("clone");
  const [state, dispatch] = useReducer(reducer, undefined, () => initialWizardV2State(level));
  // The user or the agent changed the setup; automatic changes do not count.
  const editedRef = useRef(false);
  // In the first render, before the screens read the view keys: another
  // chat's hardening job and screen must not show, or launch, here.
  useState(() => claimWizardView(conversationId));
  const viewChatRef = useRef(conversationId);
  useEffect(() => {
    if (viewChatRef.current === conversationId) return;
    claimWizardView(conversationId, viewChatRef.current === null);
    viewChatRef.current = conversationId;
  }, [conversationId]);
  const router = useRouter();
  const { data: session } = useSession();
  const guided = level === "guided";
  const pricing = usePricingTerms();
  const budget = useExecutionBudget();
  const budgetSession = budget.session;

  const patchTask = useCallback(
    (patch: Partial<TaskSlice>) => dispatch({ type: "patch", slice: "task", patch }),
    [],
  );
  const patchInputs = useCallback(
    (patch: Partial<InputsSlice>) => dispatch({ type: "patch", slice: "inputs", patch }),
    [],
  );
  const patchOptimizer = useCallback(
    (patch: Partial<OptimizerSlice>) => dispatch({ type: "patch", slice: "optimizer", patch }),
    [],
  );
  const patchWorkspace = useCallback(
    (patch: Partial<WorkspaceSlice>) => dispatch({ type: "patch", slice: "workspace", patch }),
    [],
  );
  const setWorkspaceFile = useCallback(
    (path: string, text: string | null) => dispatch({ type: "file", path, text }),
    [],
  );
  const patchMeta = useCallback(
    (patch: Partial<MetaSlice>) => dispatch({ type: "patch", slice: "meta", patch }),
    [],
  );

  // The catalog follows the setup it was asked for; a choice it no longer
  // offers is kept and reported as a step issue, never swapped silently.
  const mode = state.inputs.mode;
  // A linked Mac picks where the run starts; every server read below follows
  // that choice, so a web run is never judged on the Mac's catalog or prices.
  const [, setLinkReads] = useState(0);
  useEffect(() => onLinkChange(() => setLinkReads((count) => count + 1)), []);
  const hostedChoice = hostedRunsAvailable();
  const [runOn, setRunOn] = useState<ApiSource>(() => (webPicked() ? "hosted" : "local"));
  const runSource: ApiSource = hostedChoice && runOn === "hosted" ? "hosted" : "local";
  const modelCatalog = useModelCatalog(runSource);
  const serverSandboxes = useSandboxProviders(runSource);
  // A local folder hides the remote boxes, so the picker and the request keep only the local one.
  const sandboxProviders: SandboxProviders = useMemo(
    () =>
      serverSandboxes.catalog
        ? {
            status: "ready",
            catalog: sandboxCatalogForRepo(serverSandboxes.catalog, state.task.repo),
          }
        : serverSandboxes,
    [serverSandboxes, state.task.repo],
  );
  // Names and ids only. A repository run sends the saved secrets its
  // ascent.toml names, so a secret saved once serves every run (SKY-641).
  // A network secret serves only web chats, and the server refuses it for a run.
  const [savedSecrets, setSavedSecrets] = useState<SavedSecret[]>([]);
  useEffect(() => {
    let live = true;
    const read = () => {
      listSavedSecrets()
        .then((res) => live && setSavedSecrets(res.secrets.filter((secret) => !secret.header)))
        .catch(() => {});
    };
    read();
    window.addEventListener(SAVED_SECRETS_CHANGED_EVENT, read);
    return () => {
      live = false;
      window.removeEventListener(SAVED_SECRETS_CHANGED_EVENT, read);
    };
  }, []);
  const [catalogEntry, setCatalogEntry] = useState<{
    source: ApiSource;
    catalog: OptimizerCatalogResponse;
  } | null>(null);
  const optimizerCatalog = catalogEntry?.source === runSource ? catalogEntry.catalog : null;
  const [optimizerCatalogLoading, setOptimizerCatalogLoading] = useState(false);
  const [catalogFailedOn, setCatalogFailedOn] = useState<ApiSource | null>(null);
  const [catalogLoads, setCatalogLoads] = useState(0);
  const retryHostedCatalog = useCallback(() => setCatalogLoads((count) => count + 1), []);
  useEffect(() => {
    if (!mode) return;
    const controller = new AbortController();
    setOptimizerCatalogLoading(true);
    setCatalogFailedOn(null);
    getOptimizerCatalog(mode, controller.signal, runSource)
      .then((catalog) => {
        if (!controller.signal.aborted) setCatalogEntry({ source: runSource, catalog });
      })
      // The Web choice states this failure and offers a retry.
      .catch(() => {
        if (!controller.signal.aborted) setCatalogFailedOn(runSource);
      })
      .finally(() => {
        if (!controller.signal.aborted) setOptimizerCatalogLoading(false);
      });
    return () => controller.abort();
  }, [mode, runSource, catalogLoads]);

  // A contract whose [metric] entry is a command needs no metric.py, and one
  // whose [proposer] entry names a command offers it in the agent picker. The
  // server's parser names both; the wizard parses no TOML (SKY-770, SKY-771).
  // The editors report the repository's text on /chat; /submit has no editors, so the wizard reads it.
  const repoSetup = useRepoSetupFiles(state.task.repo);
  const repoContract = useWizardStateOptional()?.repoBase?.get(ASCENT_TOML) ?? repoSetup?.contract;
  const contract = state.task.repo
    ? contractText(state.workspace.files[ASCENT_TOML], repoContract)
    : "";
  const [checkedContract, setCheckedContract] = useState<CheckedContract | null>(null);
  useEffect(() => {
    if (!contract.trim()) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void checkContract(contract, controller.signal).then((checked) => {
        if (checked) setCheckedContract(checked);
      });
    }, CONTRACT_CHECK_DELAY_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [contract]);
  // An answer counts only for the text it checked, so an edit never keeps a stale command.
  const metricCommand =
    contract.trim() && checkedContract?.text === contract ? checkedContract.command : null;
  const proposerCommand =
    contract.trim() && checkedContract?.text === contract ? checkedContract.proposer : null;
  // The check of the current text has not answered yet: a launch waits for it.
  const contractPending = Boolean(contract.trim()) && checkedContract?.text !== contract;
  // A repository that already has a metric.py starts with it: the run request
  // must carry the metric's text. It fills an empty metric once for each
  // repository, so a metric that the user or the agent wrote, or cleared, stays.
  const loadedMetricRef = useRef<{ key: string; text: string } | null>(null);
  const currentMetric = state.workspace.metricCode;
  useEffect(() => {
    if (!repoSetup || contractPending || loadedMetricRef.current?.key === repoSetup.key) return;
    const untouched = !currentMetric.trim() || currentMetric === loadedMetricRef.current?.text;
    const text = metricCommand ? "" : withScorerImports(repoSetup.metric ?? "");
    // A failed read is not a missing file: the read that follows it still fills the metric.
    const failed = repoSetup.metric === undefined && !metricCommand;
    loadedMetricRef.current = { key: failed ? "" : repoSetup.key, text };
    if (untouched && text !== currentMetric) patchWorkspace({ metricCode: text });
  }, [repoSetup, contractPending, metricCommand, currentMetric, patchWorkspace]);
  // The app's last finished check that Skynet can reach the hosted
  // repository; the task step and Run hold until it verifies the current one.
  const [repoCheck, setRepoCheck] = useState<RepoCheck | null>(null);
  const repoTarget = repoCheckTarget(state.task.repo);
  const runProposer = useMemo(() => {
    // A draft saved before a proposer field left the server can still hold it.
    const proposer = withoutRemovedProposerFields(state.optimizer.proposer);
    // The user's CLIs are on this Mac, so a hosted run uses none; the setup keeps the pick.
    return runSource === "hosted" ? withoutCliFields(proposer) : withoutCliHarness(proposer);
  }, [state.optimizer.proposer, runSource]);

  // The setup as this run sends it, so its checks match its request.
  const runState = useMemo(
    () => ({ ...state, optimizer: { ...state.optimizer, proposer: runProposer } }),
    [state, runProposer],
  );
  const metricCallsModel = scorerCallsModel(state.workspace.metricCode);
  const submittedModels = runModels(
    runOptimizer(runState.optimizer),
    metricCallsModel && !metricOnCli(state.workspace, runState.optimizer),
    state.workspace.metricCode,
    runMetricModel(state.workspace, runProposer),
  );
  // A This Mac run bills the user's own plan, so Skynet checks no balance (SKY-1144).
  const localRun = runSource === "local" && isLocalMode();
  const noApiModels =
    localRun && cliReflects(runProposer, state.optimizer.choice) && submittedModels.length === 0;
  const ensureBudget = useCallback(
    () => budgetSession.ensure(noApiModels),
    [budgetSession, noApiModels],
  );

  const stepIssue = useCallback(
    (step: WizardStepId) =>
      computeStepIssue(runState, step, optimizerCatalog, { metricCommand, repoCheck }),
    [runState, optimizerCatalog, metricCommand, repoCheck],
  );

  // The Optimizer step is blocked only once it has a setup to judge; before
  // that, Guided's flow must not flash the step in and out.
  const optimizerBlocked =
    Boolean(mode) && computeStepIssue(runState, "optimizer", optimizerCatalog) !== null;
  const baseSteps = useMemo(() => wizardSteps(state, optimizerBlocked), [state, optimizerBlocked]);
  // A cleared limit fails the hardening Start and the run with `budget.invalid`,
  // so Guided keeps its Optimizer step, where the limit is set, until it is fixed (SKY-450).
  const [limitSeen, setLimitSeen] = useState(false);
  if (!limitSeen && budget.maxCostCents != null) setLimitSeen(true);
  const limitCleared = isLimitCleared(
    { uncapped: budget.budgetUncapped || noApiModels, limit: budget.maxCostCents },
    limitSeen,
    baseSteps,
    state.furthestStep,
  );
  const holdOptimizer = optimizerBlocked || limitCleared;
  const steps = useMemo(() => wizardSteps(state, holdOptimizer), [state, holdOptimizer]);
  // Until the account's level loads it reads as the Guided placeholder, and
  // applying that would move a reopened Standard setup off the Optimizer step
  // Guided skips; the real level arriving next never moves it back.
  // Reads the blocked flag of the render the level changed in.
  useEffect(() => {
    if (levelLoaded) dispatch({ type: "level", level, optimizerBlocked: holdOptimizer });
  }, [level, levelLoaded]);

  // The tracker drops repeats, so a re-render or a level change on the same
  // step (and StrictMode's double effect) reports nothing.
  const [stepViewed] = useState(createStepViewTracker);
  useEffect(() => {
    const viewed = stepViewed(state.step, level);
    if (viewed) track(TelemetryEvent.WizardStepViewed, { ...viewed });
  }, [stepViewed, state.step, level]);

  const canEnter = useCallback(
    (step: WizardStepId) =>
      canEnterStep(step, {
        steps,
        current: state.step,
        furthest: state.furthestStep,
        issueOf: stepIssue,
      }),
    [steps, state.furthestStep, state.step, stepIssue],
  );

  const [submitPhase, setSubmitPhase] = useState<SubmitPhase>("idle");
  const busy = submitPhase !== "idle";

  const goTo = useCallback(
    (step: WizardStepId) => {
      if (busy || !canEnter(step)) return;
      dispatch({ type: "go", step });
    },
    [busy, canEnter],
  );
  const wizardCtx = useWizardStateOptional();
  // The setup agent picks a repository only from a linked account's list.
  const connectors = useConnectors(wizardCtx !== null);
  const githubStatus = connectors.byProvider("github");
  const githubConnected =
    connectors.loading || connectors.error
      ? undefined
      : githubStatus?.connected === true && githubStatus.status !== "invalid";
  const goNext = useCallback(() => {
    const next = steps[steps.indexOf(state.step) + 1];
    if (!next) return;
    if (!canEnter(next)) {
      const inputsBlock = stepIssue("inputs");
      const issue = canMoveForward(state.step, inputsBlock) ? stepIssue(state.step) : inputsBlock;
      // No repository yet, because the host has no linked account: say that.
      const accounts = {
        byProvider: connectors.byProvider,
        loading: connectors.loading,
        error: connectors.error,
      };
      const host = unlinkedRepoHost(issue, state.task.repo, accounts, isLocalMode());
      if (host)
        toast.error(msg("submit.v2.repo.issue.connect_host", { host: REPO_HOST_NAMES[host] }));
      else if (issue) toast.error(v2Text(issue, guided));
      return;
    }
    goTo(next);
  }, [
    steps,
    state.step,
    stepIssue,
    canEnter,
    goTo,
    guided,
    state.task.repo,
    connectors.byProvider,
    connectors.loading,
    connectors.error,
  ]);
  const goPrev = useCallback(() => {
    const prev = steps[steps.indexOf(state.step) - 1];
    if (prev) goTo(prev);
  }, [steps, state.step, goTo]);

  const resolvedOptimizer = resolveOptimizer(state.optimizer.choice);

  // While the wizard's agent works, missing code reads as being written.
  const agentWriting = useWizardStateOptional()?.agentBusy ?? false;
  const stepsBlockedReason = useMemo(
    () => blockedReason(runState, optimizerCatalog, { agentWriting, metricCommand, repoCheck }),
    [runState, optimizerCatalog, agentWriting, metricCommand, repoCheck],
  );

  const {
    holds: callHolds,
    boxHoldCents,
    settled: costSettled,
  } = useModelCallHolds(submittedModels, runSource);
  const tokenSource = aggregateTokenSource(submittedModels);
  // The floor waits for the server's box hold, since the boxes are most of it.
  const runFloor =
    boxHoldCents == null || !costSettled
      ? null
      : computeRunFloor({
          boxHoldCents,
          callHoldCents: submittedModels.map(
            (model) =>
              callHolds.get(callHoldKey(model.name, model.token_source ?? "managed")) ?? null,
          ),
          unknownModel: metricModelUnpriced(state.workspace.metricCode),
        });

  // The spending limit lives on the server budget, like the slice mirror the
  // payload reads; both move together so neither drifts.
  const { maxCostCents, budgetUncapped } = budget;
  // useExecutionBudget returns new setters on each render; the session is stable.
  // A setter that changes each render loops /chat through the Changes pane (SKY-1158).
  const setMaxCostCents = useCallback(
    (value: number | null) => {
      budgetSession.setTotal(value);
      patchOptimizer({ maxCostCents: value });
    },
    [budgetSession, patchOptimizer],
  );
  const setBudgetUncapped = useCallback(
    (value: boolean) => {
      budgetSession.setUncapped(value);
      patchOptimizer({ budgetUncapped: value });
    },
    [budgetSession, patchOptimizer],
  );
  // The balance that funds the run: the hosted account's for a Web run, the Mac's own otherwise.
  const { totalCents, available: balanceKnown, shown: shownBalance } = useBalance();

  const balanceCents = runBalance(
    runOn,
    { available: balanceKnown, totalCents },
    { available: shownBalance.available, totalCents: shownBalance.totalCents },
    localRun,
  );
  // The balance must cover the spending limit, or Run holds and says both amounts.
  const overBalance = limitAboveBalance({
    uncapped: budgetUncapped || noApiModels,
    limit: maxCostCents,
    balance: balanceCents,
  });
  const runBlockedReason =
    stepsBlockedReason ??
    (overBalance ? runAboveBalanceMessage(overBalance.limit, overBalance.balance) : null);
  const { chooseBudgetUncapped, writeCloneLimit, writeAgentLimit, markRestored } = useLocalRunLimit(
    {
      localRun,
      // The chat's draft loads after the mount, so the limit starts as for a new setup.
      restored: false,
      slicedUncapped: state.optimizer.budgetUncapped,
      uncappedForced: state.optimizer.budgetUncappedForced ?? false,
      slicedLimit: state.optimizer.maxCostCents,
      startingLimit: startingLimitCents(runFloor?.floorCents ?? 0, budget.minimumTotalCents),
      limitSeen,
      limitSet: state.optimizer.limitSet ?? false,
      setMaxCostCents,
      setBudgetUncapped,
      patchOptimizer,
    },
  );

  // A chat's saved draft replaces the setup; its limit goes on the server budget again.
  const budgetRef = useRef(budget);
  useLayoutEffect(() => {
    budgetRef.current = budget;
  });
  const loadedPresetRef = useRef(false);
  const [draftLoaded, setDraftLoaded] = useState(false);
  const levelRef = useRef<ExperienceLevel | null>(null);
  const optimizerCatalogRef = useRef(optimizerCatalog);
  const limitSeenRef = useRef(limitSeen);
  useLayoutEffect(() => {
    levelRef.current = levelLoaded ? level : null;
    optimizerCatalogRef.current = optimizerCatalog;
    limitSeenRef.current = limitSeen;
  });
  const loadDraft = useCallback(
    (loaded: WizardV2State, fromAgent?: boolean) => {
      loadedPresetRef.current = true;
      // The agent's setup does not carry the user's Settings; a level that
      // loads later reaches it through the level effect.
      const next = fromAgent
        ? withAgentDraftPrefs(loaded, {
            level: levelRef.current,
            maxRuns: null,
            engine: readPref("optimizerEngine"),
            catalog: optimizerCatalogRef.current,
            screenLimit: {
              maxCostCents: budgetRef.current.maxCostCents,
              seen: limitSeenRef.current,
            },
          })
        : loaded;
      dispatch({ type: "load", state: next });
      // The draft holds its own "No limit" choice, so the This Mac default does not apply to it.
      markRestored();
      restoreSavedLimit(next.optimizer, { budget: budgetRef.current, patchSaved: patchOptimizer });
      setDraftLoaded(true);
    },
    [patchOptimizer, markRestored],
  );

  const username = session?.user?.name ?? "";
  // Submit sends this exact request, and the Web check judges it.
  const repoRequest = useMemo(() => {
    // The pick stays in the setup, but the request names the provider the
    // picker shows on the run's server: a pick that server does not offer
    // (a Mac/Web switch, a draft from the other server) sends what it shows
    // instead, and a list that is loading or failed sends no provider.
    const sandboxProvider = requestSandboxProvider(
      state.optimizer.sandboxProvider,
      sandboxProviders,
    );
    return repoRunRequest(
      { ...state, optimizer: { ...state.optimizer, proposer: runProposer, sandboxProvider } },
      {
        username,
        tokenSource,
        maxCostCents: budgetUncapped || noApiModels ? null : maxCostCents,
        // The ids belong to this app's server; a web run from the Mac cannot resolve them.
        savedSecrets: runSource === "local" ? savedSecrets : [],
        metricCommand,
      },
    );
  }, [
    state,
    runProposer,
    username,
    tokenSource,
    budgetUncapped,
    noApiModels,
    maxCostCents,
    sandboxProviders,
    runSource,
    savedSecrets,
    metricCommand,
  ]);
  const exposedCatalog =
    optimizerCatalog && optimizerCatalog.data_mode === mode ? optimizerCatalog : null;
  const hostedBlock =
    runOn === "hosted"
      ? isLocalRepo(state.task.repo)
        ? "submit.v2.run_on.blocked.local_folder"
        : hostedRunBlock({
            request: repoRequest,
            linked: hostedChoice,
            catalog: catalogFailedOn === "hosted" ? "failed" : exposedCatalog ? "ready" : "loading",
          })
      : null;

  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const submittingRef = useRef(false);
  const submittedRef = useRef(false);
  // The chat's draft (SKY-1148) lives on the server; the page keeps no copy in the browser.
  const draft = useChatDraft({
    server: setupDraftApi,
    conversationId,
    accountId,
    state,
    loadDraft,
    editedRef,
    submittedRef,
    serverWrites: wizardCtx?.setupStartTick ?? 0,
  });
  const {
    lock,
    conflict,
    synced,
    saveFailed,
    stored,
    reloadDraft,
    takeOver,
    remove: removeDraft,
    noteAgentWrite,
    prepareLaunch,
  } = draft;
  const wizardCtxRef = useRef(wizardCtx);
  useEffect(() => {
    wizardCtxRef.current = wizardCtx;
  }, [wizardCtx]);
  // A host account linked or dropped changes what Skynet can see, so the check runs again.
  const repoHostLinked = repoTarget
    ? connectors.byProvider(repoTarget.slice(0, repoTarget.indexOf(":")) as RepoHost)?.connected
    : undefined;
  useEffect(() => {
    if (!repoTarget) return;
    const split = repoTarget.indexOf(":");
    const host = repoTarget.slice(0, split) as RepoHost;
    let cancelled = false;
    // The host lists the branches only of a repository that exists and that Skynet can read.
    listGithubBranches(repoTarget.slice(split + 1), host)
      .then(() => {
        if (!cancelled) setRepoCheck({ target: repoTarget, ok: true });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const refused = repoCheckRefused(err);
        setRepoCheck({ target: repoTarget, ok: !refused, unchecked: !refused });
      });
    return () => {
      cancelled = true;
    };
  }, [repoTarget, repoHostLinked]);

  const firstBlockedStep = (): WizardStepId | null => {
    for (const step of WIZARD_V2_STEPS) {
      if (computeStepIssue(runState, step, optimizerCatalog, { metricCommand })) return step;
    }
    return null;
  };

  // A submitted run opens on its page once the splash has played.
  const openSubmitted = async (optimizationId: string, source: ApiSource = "local") => {
    submittedRef.current = true;
    removeDraft(true);
    forgetWizardSession();
    // The sidebar otherwise only refetches on its 30s poll (its live stream
    // is off while no run is active), so it kept showing "No runs here yet"
    // after the very first submit.
    if (source === "local") window.dispatchEvent(new Event("optimizations-changed"));
    const jobUrl = runHref(optimizationId, source);
    setSubmitPhase("splash");
    window.dispatchEvent(new Event("sidebar:collapse"));
    setTimeout(() => {
      setSubmitPhase("done");
      router.push(jobUrl);
      void syncPushSubscription();
    }, SUBMIT_SPLASH_HOLD_MS);
  };

  const submitFailed = (err: unknown) => {
    const envFailure = envSubmitFailure(err);
    if (envFailure) {
      if (envFailure.clashes) dispatch({ type: "envClashes", names: envFailure.clashes });
      toast.error(msg(envFailure.key, envFailure.params));
      submittingRef.current = false;
      setSubmitPhase("idle");
      return;
    }
    // The storage 409 and the balance 402 each open their own shared modal.
    if (!isStorageQuotaError(err) && !isInsufficientFundsError(err)) {
      // A refused setup check names what to change, such as an unknown connector.
      const reasons = gateReasons(err, knownErrorCodeMessage);
      if (reasons.length > 0) console.error(err);
      // A secret refused for a host also shows the fix on its own row.
      dispatch({ type: "secretHostIssues", issues: secretHostIssues(err, knownErrorCodeMessage) });
      toast.error(
        reasons.length > 0 ? reasons.join(" ") : userErrorMessage(err, msg("submit.submit_failed")),
      );
    }
    submittingRef.current = false;
    setSubmitPhase("idle");
  };

  // The server creates a repository run's budget and runs its setup check
  // (staging the checkout, inferring a setup command) on submit.
  const submitRepo = async () => {
    const request = repoRequest;
    // The link can drop after the last render; a Web choice must never start on the Mac.
    if (runOn === "hosted" && !hostedRunsAvailable()) {
      toast.error(msg("submit.v2.run_on.blocked.unlinked"));
      return;
    }
    if (runBlockedReason || !request) {
      toast.error(v2Text(runBlockedReason ?? "submit.v2.metric.issue.metric_code", guided));
      return;
    }
    submittingRef.current = true;
    setSubmitPhase("sending");
    // No host-connection check here: a public repository needs none (SKY-568).
    // For a private one, the server's setup check says to connect the host.
    try {
      const hardeningJobId = await finishedHardeningJobId(
        runOn,
        readSessionValue(WIZARD_HARDENING_KEY),
        getLatestHardeningJob,
        metricCommand,
      );
      // The chat lives on this app's server, so only a run there can name it.
      const chatId = runOn === "local" ? conversationId : null;
      // Every local run start imports the folder's .env, so the run gets its
      // current values (SKY-994).
      const runRequest = await withLocalEnvImport(request, state.task.repo, importLocalEnvSecrets);
      const result = await submitRepoRun(
        {
          ...runRequest,
          ...(hardeningJobId ? { hardening_job_id: hardeningJobId } : {}),
          ...(chatId ? { conversation_id: chatId } : {}),
        },
        undefined,
        runOn,
      );
      track(TelemetryEvent.RunSubmitted, {
        artifact_kind: "repo",
        data_mode: "single",
        optimizer: state.optimizer.choice,
        optimizer_resolved: resolvedOptimizer,
      });
      await openSubmitted(result.optimization_id, runOn);
    } catch (err) {
      submitFailed(err);
    }
  };

  const submitNow = async () => {
    if (submittingRef.current || busy) return;
    if (hostedBlock) {
      toast.error(msg(hostedBlock));
      return;
    }
    const blocked = firstBlockedStep();
    if (blocked && blocked !== "metric") {
      dispatch({ type: "go", step: blocked });
      toast.error(v2Text(computeStepIssue(runState, blocked, optimizerCatalog) ?? "", guided));
      return;
    }
    return submitRepo();
  };

  // A launch submits the chat's newest draft: the agent or the tab that holds
  // the lease may have saved after this page's last read. The loaded draft
  // shows on a later render, and the submit runs from that render. It also
  // waits until the contract text the user ran is checked, so the metric
  // command judges the files the user ran.
  const [heldLaunch, setHeldLaunch] = useState<string | null>(null);
  const submit = async () => {
    if (submittingRef.current || busy || heldLaunch !== null) return;
    const ready = await prepareLaunch();
    if (ready === "syncing") toast.info(msg("submit.setup_tab.loading"));
    // The contract check and the metric command still judge the old files.
    else if (ready === "changed") toast.info(msg("submit.setup_tab.changed"));
    else if (ready === "failed") toast.error(msg("submit.submit_failed"));
    else setHeldLaunch(contract);
  };
  const settleHeldLaunch = () => {
    const step = heldLaunchStep(heldLaunch, contract, contractPending);
    if (step === "none" || step === "wait") return;
    setHeldLaunch(null);
    // An edit after Run makes a setup the user did not run: it does not launch.
    if (step === "cancel") toast.info(msg("submit.setup_tab.changed"));
    else void submitNow();
  };
  // Runs once per launch, with the state of the render the check answered in.
  useEffect(() => settleHeldLaunch(), [heldLaunch, contract, contractPending]);

  // A submit leaves on purpose: the shared agent state starts the next run clean.
  useEffect(
    () => () => {
      if (submittedRef.current) wizardCtxRef.current?.reset();
    },
    [],
  );

  // Roles nobody picked a model for take the Settings defaults (else the
  // catalog's pick) when the catalog arrives, when a kept setup reopens and
  // whenever Settings change. A cloned run brings its own models.
  const { prefs } = useUserPrefs();
  const cloning = cloneFrom !== null;
  useEffect(() => {
    if (cloning || !modelCatalog) return;
    dispatch({
      type: "defaultModels",
      models: defaultModels(
        {
          taskModel: readPref("optimizerTaskModel"),
          reflectionModel: readPref("optimizerReflectionModel"),
        },
        modelCatalog.models.find((model) => model.is_default)?.value,
        modelCatalog.models.find((model) => model.is_strongest)?.value,
      ),
    });
    // The context prefs only signal a change; readPref holds the stored value
    // even before the provider has loaded it.
  }, [cloning, modelCatalog, prefs.optimizerTaskModel, prefs.optimizerReflectionModel]);

  // The Settings default engine applies once the task and inputs say which
  // engines fit; a cloned run or an engine set earlier keeps its choice.
  const enginePresetDone = useRef(cloning);
  useEffect(() => {
    if (enginePresetDone.current || loadedPresetRef.current || !mode) return;
    enginePresetDone.current = true;
    const engine = presetEngine(state.optimizer.choice, readPref("optimizerEngine"));
    if (engine) patchOptimizer({ choice: engine });
    // Runs once, when the setup first exists; the choice is read from that render.
  }, [mode]);

  // `?clone=` hydrates every slice it can from the source run's stored,
  // server-scrubbed payload; the user still walks it forward one step at a time.
  const cloneRan = useRef(false);
  const [cloneLoading, setCloneLoading] = useState(() => cloning);
  useEffect(() => {
    if (!cloneFrom || cloneRan.current) return;
    cloneRan.current = true;
    Promise.all([getOptimizationPayload(cloneFrom), getJob(cloneFrom).catch(() => null)])
      .then(([{ payload: stored }, job]) => {
        if (!mountedRef.current) return;
        editedRef.current = true;
        const slices = cloneToSlices(stored as Record<string, unknown>, job?.name);
        patchTask(slices.task);
        patchInputs(slices.inputs);
        patchOptimizer(slices.optimizer);
        writeCloneLimit(slices.limit);
        patchWorkspace(slices.workspace);
        patchMeta(slices.meta);
      })
      .catch(() => toast.error(msg("submit.clone.failed")))
      .finally(() => setCloneLoading(false));
    // Runs once per mount; a later ?clone= change remounts the page.
  }, []);

  // The agent can submit while the wizard is open; its unmount must then keep no draft.
  useEffect(() => {
    const agentSubmitted = (event: Event) => {
      // Another chat's submit leaves this chat's setup alone.
      const detail = (event as CustomEvent<{ conversationId?: string | null }>).detail;
      if (conversationId !== null && detail?.conversationId !== conversationId) return;
      submittedRef.current = true;
      // As after the wizard's own submit: a reload during the splash must not reopen the setup.
      forgetWizardSession();
      removeDraft();
    };
    window.addEventListener(SETUP_SUBMITTED_EVENT, agentSubmitted);
    return () => window.removeEventListener(SETUP_SUBMITTED_EVENT, agentSubmitted);
  }, [removeDraft, conversationId]);

  // A table the agent panel staged reaches the wizard by event while it is
  // open, or through the session key when it mounts later.
  useEffect(() => {
    const adopt = (detail: unknown, fromSession = false) => {
      if (!detail || typeof detail !== "object") return;
      editedRef.current = true;
      const d = detail as Record<string, unknown>;
      const picked = takeLibraryPick(d);
      if (picked) {
        patchInputs(picked);
        return;
      }
      if (!Array.isArray(d.dataset) || d.dataset.length === 0) return;
      const rows = d.dataset as Row[];
      const ws = (d.wizard_state ?? {}) as Record<string, unknown>;
      const columns =
        Array.isArray(ws.dataset_columns) && ws.dataset_columns.length > 0
          ? (ws.dataset_columns as string[])
          : Object.keys(rows[0] ?? {});
      const label = typeof d.dataset_filename === "string" ? d.dataset_filename : "dataset.json";
      const stagedId = typeof d.staged_dataset_id === "string" ? d.staged_dataset_id : null;
      const roles = stagedDatasetRoles(
        ws,
        columns,
        fromSession ? wizardCtxRef.current?.state : undefined,
      );
      patchInputs(inputsFromRows(rows, columns, label, stagedId, roles));
    };
    try {
      const raw = window.sessionStorage.getItem(STAGED_HANDOFF_KEY);
      if (raw) {
        window.sessionStorage.removeItem(STAGED_HANDOFF_KEY);
        adopt(JSON.parse(raw), true);
      }
    } catch {
      try {
        window.sessionStorage.removeItem(STAGED_HANDOFF_KEY);
      } catch {}
    }
    const handler = (event: Event) => adopt((event as CustomEvent).detail);
    window.addEventListener(STAGED_HANDOFF_EVENT, handler);
    return () => window.removeEventListener(STAGED_HANDOFF_EVENT, handler);
  }, [patchInputs]);

  // Agent writes land in the slices they name, once per pulse. The shared
  // agent state outlives a chat switch, so a pulse from before the mount
  // belongs to the last chat and does not replay here.
  const agentPulseTick = wizardCtx?.agentPulseTick ?? 0;
  // One turn's tool results can land in one render: every write since the
  // last applied pulse counts, not only the latest.
  const appliedPulseRef = useRef(agentPulseTick);
  // State, not the ref: the agent's move waits for the render that holds the write.
  const [appliedPulse, setAppliedPulse] = useState(agentPulseTick);
  useAgentPulse(agentPulseTick, () => {
    const shared = wizardCtx?.state;
    const keys = pulseKeysAfter(wizardCtx?.agentPulseLog ?? [], appliedPulseRef.current);
    appliedPulseRef.current = agentPulseTick;
    setAppliedPulse(agentPulseTick);
    if (!shared || keys.length === 0) return;
    editedRef.current = true;
    noteAgentWrite();
    let rolesWritten = false;
    // Two repository writes can land in one pulse while `state` is still the
    // render's; the draft written first is the base for the second.
    let repo = state.task.repo;
    for (const key of branchLast(keys)) {
      switch (key) {
        case "job_name":
          if (typeof shared.job_name === "string") patchMeta({ name: shared.job_name });
          break;
        case "job_description":
          if (typeof shared.job_description === "string")
            patchMeta({ description: shared.job_description });
          break;
        case "is_private":
          if (typeof shared.is_private === "boolean") patchMeta({ isPrivate: shared.is_private });
          break;
        case "task_objective":
          if (typeof shared.task_objective === "string")
            patchTask({ objective: shared.task_objective });
          break;
        case "task_background":
          if (typeof shared.task_background === "string")
            patchTask({ background: shared.task_background });
          break;
        case "repository": {
          // The user picked a folder; the agent cannot swap it for a repository.
          if (typeof shared.repository !== "string" || !shared.repository || isLocalRepo(repo))
            break;
          repo = withRepository(repo, shared.repository);
          patchTask({ repo });
          break;
        }
        case "repo_branch": {
          if (typeof shared.repo_branch !== "string" || isLocalRepo(repo)) break;
          repo = withBranch(repo, shared.repo_branch);
          patchTask({ repo });
          break;
        }
        case "data_mode":
          if (shared.data_mode) patchInputs({ mode: shared.data_mode });
          break;
        case "input_fields":
        case "expected_field":
          rolesWritten = true;
          break;
        case "split_fractions":
          if (shared.split_fractions) patchInputs({ split: shared.split_fractions });
          break;
        case "shuffle":
          if (typeof shared.shuffle === "boolean") patchInputs({ shuffle: shared.shuffle });
          break;
        case "optimizer_choice":
          if (shared.optimizer_choice) patchOptimizer({ choice: shared.optimizer_choice });
          break;
        case "model_config":
          if (typeof shared.model_config?.name === "string" && shared.model_config.name)
            patchOptimizer({
              taskModel: {
                ...emptyModelConfig(),
                ...(shared.model_config as unknown as Partial<ModelConfig>),
              },
            });
          break;
        case "reflection_model_config":
          if (
            typeof shared.reflection_model_config?.name === "string" &&
            shared.reflection_model_config.name
          )
            patchOptimizer({
              reflectionModel: {
                ...emptyModelConfig(),
                ...(shared.reflection_model_config as unknown as Partial<ModelConfig>),
              },
            });
          break;
        case "max_cost_cents":
          // Only a This Mac run starts at "No limit", so only there does the
          // agent's limit also set the "No limit" choice.
          if (shared.max_cost_cents !== undefined) writeAgentLimit(shared.max_cost_cents);
          break;
        case "run_code":
          if (typeof shared.run_code === "string") patchWorkspace({ runCode: shared.run_code });
          break;
        case "metric_code":
          // A staged sample carries a DSPy metric from the older flow, not
          // this workspace's scorer; pasting it would also read as a hand edit
          // and keep the coding agent from writing the real one.
          if (keys.includes("staged_dataset_id")) break;
          if (typeof shared.metric_code === "string")
            patchWorkspace({ metricCode: shared.metric_code });
          break;
        case "ascent_toml":
          if (typeof shared.ascent_toml === "string")
            setWorkspaceFile(ASCENT_TOML, shared.ascent_toml);
          break;
        case "workspace_files":
          for (const [path, text] of Object.entries(shared.workspace_files ?? {}))
            if (typeof text === "string" && state.workspace.files[path] !== text)
              setWorkspaceFile(path, text);
          break;
        case "workspace_deleted":
          // The list comes whole; a file it names leaves the drafts. The list
          // goes in first, so the last draft's delete keeps the draft commit.
          if (Array.isArray(shared.workspace_deleted)) {
            patchWorkspace({ deleted: shared.workspace_deleted });
            for (const path of shared.workspace_deleted)
              if (path in state.workspace.files) setWorkspaceFile(path, null);
          }
          break;
        case "workspace_base":
          if (typeof shared.workspace_base === "string")
            patchWorkspace({ filesBase: shared.workspace_base });
          break;
        case "staged_dataset_id": {
          const stagedId = shared.staged_dataset_id;
          if (typeof stagedId !== "string" || stagedId === state.inputs.stagedDatasetId) break;
          void loadStagedRows(stagedId, () => mountedRef.current).then((loaded) => {
            if (!loaded) return;
            const roles = rolesFromFields(
              loaded.columns,
              shared.input_fields,
              typeof shared.expected_field === "string" ? shared.expected_field : null,
            );
            patchInputs(
              inputsFromRows(loaded.rows, loaded.columns, "dataset.json", stagedId, roles),
            );
          });
          break;
        }
      }
    }
    // Applied after the loop so the mode the roles imply wins over a data_mode
    // in the same pulse, and once even when both role keys arrive.
    if (rolesWritten) {
      const inputs = state.inputs;
      patchInputs(
        inputsWithRoles(
          inputs.columns,
          shared.input_fields ?? inputs.inputFields,
          typeof shared.expected_field === "string" ? shared.expected_field : inputs.expectedField,
          tableRows(inputs),
        ),
      );
    }
    // Runs once per agent pulse; the keys and state are read from that render.
  });

  // Local edits go back so the agent sees the form it is talking about.
  const handDataFlagRef = useRef(false);
  useEffect(() => {
    if (!wizardCtx) return;
    const s = wizardCtx.state;
    const { task, inputs, optimizer, workspace, meta } = state;
    const outgoing = {
      job_name: meta.name || undefined,
      job_description: meta.description || undefined,
      is_private: meta.isPrivate,
      task_objective: task.objective || undefined,
      task_background: task.background || undefined,
      ...agentRepoFields(task.repo),
      ...agentRepoCheckFields(task.repo, repoCheck),
      github_connected: githubConnected,
      data_mode: inputs.mode ?? undefined,
      staged_dataset_id: inputs.stagedDatasetId ?? undefined,
      source_dataset_id: inputs.sourceDatasetId ?? undefined,
      optimizer_choice: optimizer.choice,
      run_code: workspace.runCode || undefined,
      metric_code: workspace.metricCode || undefined,
      ascent_toml: workspace.files[ASCENT_TOML] || undefined,
      // ascent.toml has its own field; the agent sees the other repo files here.
      workspace_files: otherFiles(workspace.files),
      workspace_deleted: workspace.deleted?.length ? workspace.deleted : undefined,
      env_secret_clashes: envSecretClashesState(task.repo),
      // Only while drafts exist: the agent pins the first new draft to the commit it reads then.
      workspace_base:
        Object.keys(workspace.files).length > 0 || workspace.deleted?.length
          ? workspace.filesBase || undefined
          : undefined,
      dataset_columns: inputs.columns.length > 0 ? inputs.columns : undefined,
      dataset_case_count:
        inputs.mode === "pairs" && inputsRowCount(inputs) > 0 ? inputsRowCount(inputs) : undefined,
      input_fields: inputs.inputFields.length > 0 ? inputs.inputFields : undefined,
      expected_field: inputs.expectedField ?? undefined,
      spending_floor_cents: runFloor?.floorCents,
      // The agent's Continue refuses a limit above it, as the wizard's own does (SKY-792).
      wallet_balance_cents: balanceCents ?? undefined,
      cloned_run: cloning || undefined,
    } as const;
    for (const key of Object.keys(outgoing) as Array<keyof typeof outgoing>) {
      const value = outgoing[key];
      const held = s[key];
      // A list is rebuilt on every render; only a changed one is a new value.
      const same =
        Array.isArray(value) && Array.isArray(held)
          ? value.length === held.length && value.every((v, i) => v === held[i])
          : isTextMap(value) && isTextMap(held)
            ? sameTextMap(value, held)
            : held === value;
      if (same) continue;
      if (value === undefined) wizardCtx.clearField(key);
      else wizardCtx.setField(key, value, "user");
    }
    // A table loaded by hand lives only in the browser, with no staged id,
    // so the agent learns it is there from the flag. Only a flag set here is
    // cleared here: the panel sets its own when it stages a dataset.
    const handData = inputs.cases.length > 0;
    if (handData && !s.dataset_ready) {
      wizardCtx.setField("dataset_ready", true, "user");
      handDataFlagRef.current = true;
    } else if (!handData && handDataFlagRef.current) {
      handDataFlagRef.current = false;
      if (s.dataset_ready) wizardCtx.clearField("dataset_ready");
    }
  }, [wizardCtx, state, runFloor, balanceCents, cloning, githubConnected, repoCheck]);

  const agentWritesDraft = lock === "agent" || (wizardCtx?.agentWritingFields?.length ?? 0) > 0;
  const draftStatus = useMemo<SetupDraftStatus>(
    () => ({
      lock,
      agentWriting: agentWritesDraft,
      conflict,
      syncing: conversationId !== null && !synced,
      saveFailed,
      stored,
      reload: reloadDraft,
      takeOver,
    }),
    [
      lock,
      agentWritesDraft,
      conflict,
      conversationId,
      synced,
      saveFailed,
      stored,
      reloadDraft,
      takeOver,
    ],
  );

  // The setup's own effects (default models, a saved limit) use the plain
  // setters; only these, which the form and the agent call, count as edits.
  const edits = useMemo(() => {
    const edit =
      <A extends unknown[]>(set: (...args: A) => void) =>
      (...args: A) => {
        editedRef.current = true;
        set(...args);
      };
    return {
      patchTask: edit(patchTask),
      patchInputs: edit(patchInputs),
      patchOptimizer: edit(patchOptimizer),
      patchWorkspace: edit(patchWorkspace),
      setWorkspaceFile: edit(setWorkspaceFile),
      patchMeta: edit(patchMeta),
      setMaxCostCents: edit(setMaxCostCents),
      setBudgetUncapped: edit(chooseBudgetUncapped),
    };
  }, [
    patchTask,
    patchInputs,
    patchOptimizer,
    patchWorkspace,
    setWorkspaceFile,
    patchMeta,
    setMaxCostCents,
    chooseBudgetUncapped,
  ]);

  const value: WizardV2Shell = {
    restored: draftLoaded,
    draft: draftStatus,
    cloneLoading,
    state,
    goTo,
    goNext,
    goPrev,
    steps,
    canEnter,
    stepIssue,
    ...edits,
    fillMaxCostCents: setMaxCostCents,
    resolvedOptimizer,
    optimizerCatalog: exposedCatalog,
    optimizerCatalogLoading,
    runBlockedReason,
    appliedPulse,
    repoCheck,
    metricCommand,
    proposerCommand,
    ensureBudget,
    submit,
    submitting: submitPhase !== "idle" || heldLaunch !== null,
    runFloor,
    costSettled,
    tokenSource,
    maxCostCents,
    budgetUncapped: budgetUncapped || noApiModels,
    balanceCents,
    localRun,
    noApiModels,
    guided,
    submitPhase,
    hostedChoice,
    runOn,
    setRunOn,
    runSource,
    hostedBlock,
    retryHostedCatalog,
    sandboxProviders,
    limitCleared,
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** The shell's context, with the submit phase only the frame draws. */
export function useWizardV2Shell(): WizardV2Shell {
  const context = useContext(Ctx);
  if (!context) throw new Error("WizardV2Provider is required");
  return context;
}

/** The shell's context, or null outside the wizard. */
export function useWizardV2ShellOptional(): WizardV2Shell | null {
  return useContext(Ctx);
}

export function useWizardV2(): WizardV2Context {
  return useWizardV2Shell();
}
