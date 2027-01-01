/** The rules that T3 keeps for all projects and that one project can replace: when a chat is done, and how texts are written. */
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { resolveWorktreeCleanup, type RpcSuccess, type WS_METHODS } from "./t3.ts";
import { LocalChatError, type ModelChoice, type ProjectRules, type WorktreeCleanupRules } from "./types.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;

const MAX_INSTRUCTIONS = 20_000;
const MAX_PREFIX = 100;
const MAX_DAYS = 3_650;

const T3_KEYS = {
  doneAfterDays: "sidebarAutoSettleAfterDays",
  doneOnMerge: "sidebarAutoSettleOnMerge",
  keepWithPullRequest: "sidebarAutoSettleKeepPullRequests",
  textModel: "textGenerationModelSelection",
  titleInstructions: "threadTitleInstructions",
  commitModel: "sourceControlWriterModelSelection",
  commitStyle: "sourceControlWritingStyle",
  branchMode: "branchNamingMode",
  branchPrefix: "branchNamePrefix",
  branchInstructions: "branchNameInstructions",
  guideModel: "reviewGuideModelSelection",
  guideInstructions: "reviewGuideInstructions",
  permissionMode: "defaultRuntimeMode",
  responseStreaming: "responseStreamingMode",
  continueAfterRestart: "continueThreadsAfterServerUpdate",
  startFromRemote: "newWorktreesStartFromOrigin",
  submodules: "worktreeSubmodules",
  envMode: "defaultThreadEnvMode",
  worktreeCleanup: "worktreeCleanup",
  accounts: "providerInstances",
  autoPull: "defaultAutoPull",
  removeAgentCredits: "removeAgentCreditsOnMerge",
} as const satisfies { readonly [K in keyof ProjectRules]: keyof Settings };

export const RULE_NAMES = Object.keys(T3_KEYS) as ReadonlyArray<keyof ProjectRules>;
export const t3KeyOf = (name: keyof ProjectRules) => T3_KEYS[name];

function invalid(message: string): never {
  throw new LocalChatError("invalid", message);
}

export function requireModel(model: ModelChoice): ModelChoice {
  if (typeof model?.account !== "string" || !model.account || typeof model.model !== "string" || !model.model) {
    invalid("The model needs an account and a model id.");
  }
  return model;
}

function text(value: unknown, max: number, what: string): string {
  return typeof value === "string" && value.length <= max ? value.trim() : invalid(`${what} is a text of ${max} characters or less.`);
}

const flag = (value: unknown, what: string) => (typeof value === "boolean" ? value : invalid(`${what} is true or false.`));

function oneOf<const T extends string>(value: unknown, all: readonly T[], what: string): T {
  return all.find((each) => each === value) ?? invalid(`${what} is one of ${all.join(", ")}.`);
}

export const toWorktreeCleanup = ({ worktreeKeepWhen: keepWhen, ...ages }: ReturnType<typeof resolveWorktreeCleanup>): WorktreeCleanupRules => ({ keepWhen, ...ages });

/** With every rule off this is the same as T3's own "off", and the choice of the files to keep stays. */
function cleanupPolicy(rules: WorktreeCleanupRules) {
  const days = (value: number | null, min: number, what: string) =>
    value === null || (Number.isInteger(value) && value >= min && value <= MAX_DAYS) ? value : invalid(`${what} is null or ${min} to ${MAX_DAYS}.`);
  const ages = {
    worktreeAfterDays: days(rules?.worktreeAfterDays, 1, "worktreeAfterDays"),
    worktreeSettledAfterDays: days(rules.worktreeSettledAfterDays, 0, "worktreeSettledAfterDays"),
    worktreeOnMerge: flag(rules.worktreeOnMerge, "worktreeOnMerge"),
    worktreeOnDelete: flag(rules.worktreeOnDelete, "worktreeOnDelete"),
    worktreeUnchanged: flag(rules.worktreeUnchanged, "worktreeUnchanged"),
  };
  const worktreeKeepWhen = oneOf(rules.keepWhen, ["any-local-files", "uncommitted-changes", "tracked-changes"], "keepWhen");
  return { mode: "custom" as const, rules: { worktreeKeepWhen, ...ages } };
}

/** Each checks the value from the caller and gives what T3 stores. */
const TO_T3: { readonly [K in keyof ProjectRules]: (value: ProjectRules[K]) => unknown } = {
  doneAfterDays: (days) =>
    days === null || (Number.isInteger(days) && days >= 1 && days <= 90) ? days : invalid("doneAfterDays is null or 1 to 90."),
  doneOnMerge: (on) => flag(on, "doneOnMerge"),
  keepWithPullRequest: (on) => flag(on, "keepWithPullRequest"),
  textModel: (model) => toModelSelection(requireModel(model)),
  titleInstructions: (value) => text(value, MAX_INSTRUCTIONS, "titleInstructions"),
  commitModel: (model) => (model === null ? null : toModelSelection(requireModel(model))),
  commitStyle: (style) => ({
    mode: oneOf(style?.mode, ["repo_conventions", "conventional_commits", "custom"], "commitStyle.mode"),
    customInstructions: text(style.instructions, MAX_INSTRUCTIONS, "commitStyle.instructions"),
    followChangeRequestTemplates: flag(style.useTemplates, "commitStyle.useTemplates"),
  }),
  branchMode: (mode) => oneOf(mode, ["static", "semantic", "custom"], "branchMode"),
  branchPrefix: (value) => text(value, MAX_PREFIX, "branchPrefix"),
  branchInstructions: (value) => text(value, MAX_INSTRUCTIONS, "branchInstructions"),
  guideModel: (model) => (model === null ? null : toModelSelection(requireModel(model))),
  guideInstructions: (value) => text(value, MAX_INSTRUCTIONS, "guideInstructions"),
  permissionMode: (mode) => oneOf(mode, ["approval-required", "auto-accept-edits", "auto", "full-access"], "permissionMode"),
  responseStreaming: (mode) => oneOf(mode, ["turn", "paragraph"], "responseStreaming"),
  continueAfterRestart: (on) => flag(on, "continueAfterRestart"),
  startFromRemote: (on) => flag(on, "startFromRemote"),
  submodules: (choice) => (choice === null ? null : oneOf(choice, ["recursive", "top-level", "none"], "submodules")),
  // T3 takes no "no choice" from a project: a reset does that.
  envMode: (mode) => oneOf(mode, ["local", "worktree"], "envMode"),
  worktreeCleanup: cleanupPolicy,
  accounts: (accounts) =>
    Object.fromEntries(Object.entries(accounts ?? invalid("accounts names each account.")).map(([account, on]) => [account, { enabled: flag(on, "accounts") }])),
  autoPull: (on) => flag(on, "autoPull"),
  removeAgentCredits: (on) => flag(on, "removeAgentCredits"),
};

/** The changed rules under T3's names. A name that is not in `allowed` is an error. */
export function rulesToT3(change: Partial<ProjectRules>, allowed: ReadonlyArray<keyof ProjectRules> = RULE_NAMES): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  for (const [name, value] of Object.entries(change)) {
    const known = allowed.find((each) => each === name) ?? invalid(`${JSON.stringify(name)} is not one of these rules.`);
    if (value !== undefined) patch[T3_KEYS[known]] = (TO_T3[known] as (value: unknown) => unknown)(value);
  }
  return patch;
}

/** T3 resolves the accounts of a project on their own, so they are not here. */
export function toRules(settings: Settings): Omit<ProjectRules, "accounts"> {
  const { mode, customInstructions, followChangeRequestTemplates } = settings.sourceControlWritingStyle;
  return {
    doneAfterDays: settings.sidebarAutoSettleAfterDays,
    doneOnMerge: settings.sidebarAutoSettleOnMerge,
    keepWithPullRequest: settings.sidebarAutoSettleKeepPullRequests,
    textModel: fromModelSelection(settings.textGenerationModelSelection),
    titleInstructions: settings.threadTitleInstructions,
    commitModel: settings.sourceControlWriterModelSelection && fromModelSelection(settings.sourceControlWriterModelSelection),
    commitStyle: { mode, instructions: customInstructions, useTemplates: followChangeRequestTemplates },
    branchMode: settings.branchNamingMode,
    branchPrefix: settings.branchNamePrefix,
    branchInstructions: settings.branchNameInstructions,
    guideModel: settings.reviewGuideModelSelection && fromModelSelection(settings.reviewGuideModelSelection),
    guideInstructions: settings.reviewGuideInstructions,
    permissionMode: settings.defaultRuntimeMode,
    responseStreaming: settings.responseStreamingMode,
    continueAfterRestart: settings.continueThreadsAfterServerUpdate,
    startFromRemote: settings.newWorktreesStartFromOrigin,
    submodules: settings.worktreeSubmodules,
    envMode: settings.defaultThreadEnvMode,
    worktreeCleanup: toWorktreeCleanup(resolveWorktreeCleanup(settings, null)),
    autoPull: settings.defaultAutoPull,
    removeAgentCredits: settings.removeAgentCreditsOnMerge,
  };
}
