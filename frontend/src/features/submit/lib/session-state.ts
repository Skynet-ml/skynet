import type { RepoHost } from "@/shared/lib/api";
import { subscriptionFromPick } from "@/shared/lib/cli-providers";
import { storedOptimizerChoice } from "@/shared/types/unified-run";
import { emptyRepoDraft, type WizardV2State } from "./wizard-v2";

/**
 * Where the open setup is kept for its tab, so a reload lands on the same
 * step with the same answers. A new name on purpose: the retired drafts'
 * keys are wiped on every visit.
 */
export const WIZARD_SESSION_KEY = "skynet.wizard.session.v1";

/**
 * What the setup's screens hold beside its answers, kept for the same tab and
 * read back only when the setup itself came back: the screen on view inside
 * the step.
 */
export const WIZARD_SCREEN_KEY = "skynet.wizard.screen.v1";
// The setup's hardening job is found by this id. It goes with the setup, so a
// submit or Start new drops it and the next setup never shows the old job.
export const WIZARD_HARDENING_KEY = "skynet.wizard.hardening-draft.v1";
export const WIZARD_VIEW_KEYS = [WIZARD_SCREEN_KEY, WIZARD_HARDENING_KEY] as const;
// The chat the view keys belong to; the tab keeps one setup's view at a time.
export const WIZARD_VIEW_CHAT_KEY = "skynet.wizard.view-chat.v1";

const SLICES = ["task", "inputs", "optimizer", "workspace", "meta"] as const;
// The hosts a stored draft may name. A type-keyed record, not REPO_HOSTS: the api module
// pulls React in at run time, and the typecheck still keeps the two lists the same.
const REPO_HOST_SET: Record<RepoHost, true> = { github: true, gitlab: true };

/**
 * Serialize a setup for the tab's session storage, without the values of
 * its repository secrets.
 *
 * Args:
 *   account: Who the setup belongs to.
 *   state: The wizard's state.
 *
 * Returns:
 *   The stored text.
 */
export function encodeWizardSession(account: string, state: WizardV2State): string {
  const repo = state.task.repo;
  // A secret value never goes to storage; after a reload the user types it
  // again. The setup check's fix message goes with it, since it may be stale.
  const kept = repo?.secrets?.length
    ? {
        ...state,
        task: { ...state.task, repo: { ...repo, secrets: repo.secrets.map(({ hostIssue: _, ...secret }) => ({ ...secret, value: "" })) } },
      }
    : state;
  return JSON.stringify({ account, state: kept });
}

/**
 * Read back a setup kept for this tab, or nothing when it is missing,
 * malformed, from another account or from an older shape. A draft from
 * before DSPy program setups were retired comes back on a repository target.
 *
 * Args:
 *   raw: The stored text, or null.
 *   account: The signed-in account.
 *   steps: The wizard's step ids.
 *
 * Returns:
 *   The setup, or null.
 */
export function decodeWizardSession(
  raw: string | null,
  account: string,
  steps: readonly string[],
): WizardV2State | null {
  if (!raw) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object") return null;
  const { account: owner, state } = parsed as { account?: unknown; state?: unknown };
  if (owner !== account || !state || typeof state !== "object") return null;
  const s = state as Record<string, unknown>;
  if (typeof s.step !== "string" || !steps.includes(s.step)) return null;
  if (typeof s.furthestStep !== "string" || !steps.includes(s.furthestStep)) return null;
  if (!SLICES.every((slice) => s[slice] && typeof s[slice] === "object")) return null;
  const decoded = state as WizardV2State;
  // A draft from before SKY-1246 can hold a CLI subscription as the task model. Only the proposer runs on a
  // subscription now, so that task model goes back to the Settings default.
  const restored = subscriptionFromPick(decoded.optimizer.taskModel?.name)
    ? {
        ...decoded,
        optimizer: {
          ...decoded.optimizer,
          taskModel: null,
          followsDefaults: { ...decoded.optimizer.followsDefaults, taskModel: true },
        },
      }
    : decoded;
  const repo = (s.task as Record<string, unknown>).repo;
  if (repo && typeof repo === "object") {
    // SKY-1322 removed Bitbucket. A draft saved before that can still name it, and every
    // repository call and the submit would fail on it, so that repository starts over.
    const provider = (repo as Record<string, unknown>).provider;
    const retired = provider !== undefined && !Object.hasOwn(REPO_HOST_SET, provider as string);
    return retired ? { ...restored, task: { ...restored.task, repo: emptyRepoDraft() } } : restored;
  }
  // A draft from before DSPy program setups were retired has no repository.
  // It moves onto a repository target and keeps its objective, metric and name.
  // A repository run has no Inputs step until its interview finds one, so a
  // draft left there moves on to the next step.
  const next = steps[steps.indexOf("inputs") + 1] as WizardV2State["step"];
  const moved = (id: WizardV2State["step"]) => (id === "inputs" && !restored.task.needsData ? next : id);
  return {
    ...restored,
    step: moved(restored.step),
    furthestStep: moved(restored.furthestStep),
    task: { ...restored.task, repo: emptyRepoDraft() },
    inputs: { ...restored.inputs, mode: "single" },
    optimizer: { ...restored.optimizer, choice: storedOptimizerChoice(restored.optimizer.choice) ?? "auto" },
  };
}

/**
 * Whether the wizard offers the account's left setup back before it mounts.
 *
 * A clone starts from its source run, and a reload finds the tab's own setup,
 * so neither gets the offer. A tab copy this build cannot read does not count
 * as a reload, so it does not hide the left setup. The caller decodes the
 * left setup once and passes whether it is readable.
 *
 * Args:
 *   input.tab: The tab's saved setup text, if any.
 *   input.leftReadable: Whether the account's left setup decodes.
 *   input.account: The signed-in account.
 *   input.steps: The wizard's step ids.
 *   input.cloning: Whether the page opens a clone of a run.
 *
 * Returns:
 *   True when the left setup is readable and nothing else takes its place.
 */
export function offersLeftSetup(input: {
  tab: string | null;
  leftReadable: boolean;
  account: string;
  steps: readonly string[];
  cloning: boolean;
}): boolean {
  const { tab, leftReadable, account, steps, cloning } = input;
  if (cloning || decodeWizardSession(tab, account, steps) !== null) return false;
  return leftReadable;
}

/**
 * Read one of the tab's saved values, or null when storage is blocked.
 *
 * Args:
 *   key: The session storage key.
 *
 * Returns:
 *   The stored text, or null.
 */
export function readSessionValue(key: string): string | null {
  try {
    return window.sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

/**
 * Keep a value for the tab; full or blocked storage just drops it.
 *
 * Args:
 *   key: The session storage key.
 *   value: The text to keep.
 */
export function keepSessionValue(key: string, value: string): void {
  try {
    window.sessionStorage.setItem(key, value);
  } catch {}
}

/**
 * Give the tab's view keys (the screen, the hardening draft id) to a chat. A
 * reload of the same chat keeps them. Another chat, or a new chat with no id
 * yet, starts with none, so it never shows or launches with the last chat's
 * hardening job. A new chat that gets its id (`adopt`) keeps its own.
 *
 * Args:
 *   chat: The chat the setup belongs to, or null before it exists.
 *   adopt: The setup on screen is the same one; its chat only got an id.
 */
export function claimWizardView(chat: string | null, adopt = false): void {
  if (!adopt && (chat === null || readSessionValue(WIZARD_VIEW_CHAT_KEY) !== chat)) {
    try {
      for (const key of WIZARD_VIEW_KEYS) window.sessionStorage.removeItem(key);
    } catch {}
  }
  keepSessionValue(WIZARD_VIEW_CHAT_KEY, chat ?? "");
}

/**
 * The index of the screen a reload reopens inside the step: the saved one
 * while the step still has it, else the step's first.
 *
 * Args:
 *   screens: The step's screens, in order.
 *   saved: The screen on view before the reload, or null.
 *
 * Returns:
 *   The screen's index.
 */
export function reopenedPage(screens: readonly string[], saved: string | null): number {
  return saved === null ? 0 : Math.max(0, screens.indexOf(saved));
}

/**
 * Whether a left setup holds anything worth offering back: an answer, data,
 * a repository or a step past the first.
 *
 * Args:
 *   state: The wizard's state as the user left it.
 *
 * Returns:
 *   True when a return to the wizard should offer it back.
 */
export function setupWorthKeeping(state: WizardV2State): boolean {
  return (
    state.furthestStep !== "task" ||
    Boolean(state.task.objective.trim() || state.task.background.trim() || state.meta.name.trim()) ||
    Boolean(state.task.repo.repository.trim()) ||
    Boolean(state.task.repo.localPath?.trim()) ||
    state.inputs.cases.length > 0 ||
    state.inputs.stagedDatasetId !== null ||
    Boolean(state.inputs.sourceDatasetId)
  );
}
