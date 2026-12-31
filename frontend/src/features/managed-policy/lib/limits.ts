/** What a policy allows for the permission mode of a chat, and for one coding CLI. */
import type { ManagedPolicySummary, PermissionMode } from "@/features/local-engine/types";
import { CHAT_MODES, type ChatMode } from "@/shared/lib/chat-mode";
import { isLocked, shownPolicy } from "./policy-store";
import type { ManagedPolicy } from "../types";

/** The engine's modes in the order of `CHAT_MODES`: from strict to free. */
const ENGINE_MODES: readonly PermissionMode[] = ["approval-required", "auto-accept-edits", "auto", "full-access"];

/** The mode that the organization chose for each new chat, or null when the user chooses. */
export function lockedMode(policy: ManagedPolicySummary | null): ChatMode | null {
  if (!policy || !isLocked(policy.lockedSettings, "defaultRuntimeMode")) return null;
  return CHAT_MODES[ENGINE_MODES.indexOf(policy.values.defaultRuntimeMode as PermissionMode)] ?? null;
}

/**
 * The modes that the policy leaves to the user, from strict to free. A chosen mode is where a new chat
 * starts, as in T3: a chat that exists (`started`) keeps its own mode, under the ceiling.
 */
export function allowedModes(policy: ManagedPolicySummary | null, started = false): readonly ChatMode[] {
  const chosen = started ? null : lockedMode(policy);
  if (chosen) return [chosen];
  const ceiling = policy?.limits.maxRuntimeMode;
  return ceiling ? CHAT_MODES.slice(0, ENGINE_MODES.indexOf(ceiling) + 1) : CHAT_MODES;
}

/** The broadest allowed mode that is not above `mode`, as the engine picks it. */
export function clampMode(mode: ChatMode, allowed: readonly ChatMode[]): ChatMode {
  return allowed.includes(mode) ? mode : (allowed.at(-1) ?? "supervised");
}

// The same names as `_DRIVERS` in backend/core/local/t3/accounts.py.
const DRIVERS: Readonly<Record<string, string>> = { "claude-code": "claudeAgent", "codex-cli": "codex", copilot: "githubCopilot" };

/** Skynet's fields that set how a CLI starts, with the engine's name of each. */
const LAUNCH_FIELDS: Readonly<Record<string, readonly string[]>> = {
  program: ["config.binaryPath", "config.commandPath"],
  launchFlags: ["config.launchArgs", "config.commandArgs"],
  configFolder: ["config.homePath", "config.shadowHomePath"],
  serverUrl: ["config.serverUrl"],
  serverPassword: ["config.serverUrl"],
  env: ["environment"],
};

export interface CliPolicy {
  /** The organization does not allow this CLI: no new account and no sign-in. A sign-out still works. */
  readonly refused: ManagedPolicy | null;
  /** All accounts and settings of the CLI are locked. */
  readonly locked: ManagedPolicy | null;
  /** The note of one settings field, by Skynet's name of it, or null when the user can change it. */
  field(key: string): ManagedPolicy | null;
}

const FREE: CliPolicy = { refused: null, locked: null, field: () => null };

/** What the policy allows for one CLI, by Skynet's id of it. */
export function cliPolicy(policy: ManagedPolicySummary | null, provider: string): CliPolicy {
  if (!policy) return FREE;
  const driver = provider.startsWith("acp:") ? "acpRegistry" : (DRIVERS[provider] ?? provider);
  const { allowedDrivers, lockedInstanceFields } = policy.limits;
  const note = shownPolicy(policy);
  const fields = lockedInstanceFields?.[driver] ?? [];
  return {
    refused: allowedDrivers && !allowedDrivers.includes(driver) ? note : null,
    locked: isLocked(policy.lockedSettings, "providerInstances") ? note : null,
    field(key) {
      const paths = LAUNCH_FIELDS[key];
      if (!paths) return null;
      return paths.some((path) => fields.some((one) => one === path || one.startsWith(`${path}.`))) ? note : null;
    },
  };
}
