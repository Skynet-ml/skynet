import type { ModelConfig } from "@/shared/types/api";
import { storedOptimizerChoice, type OptimizerChoice } from "@/shared/types/unified-run";
import { LEGACY_CHAT_MODES, type ChatMode, type LegacyTrustMode } from "@/shared/lib/chat-mode";

type CodeAssistDefault = "auto" | "manual";
type SplitModeDefault = "auto" | "manual";

export interface UserPrefs {
  wizardCodeAssist: CodeAssistDefault;
  wizardSplitMode: SplitModeDefault;
  agentTrustMode: ChatMode | LegacyTrustMode;
  // Whether the agent may call its tools from a script (code mode).
  agentCodeMode: boolean;
  /** Whether the user confirmed code mode once; later switches need no dialog. */
  agentCodeModeConfirmed: boolean;
  /** Whether the Skynet agent's commands on this Mac run in the OS sandbox. */
  agentCommandSandbox: boolean;
  // The Mac app's last composer pick that a message used (agent panel):
  // a model id, or null for the catalog's default. New
  // conversations start on it; see composerSeed.
  composerModel: string | null;
  // Companion thinking level for composerModel; null runs the model default.
  composerEffort: string | null;
  // Seeds for the Optimizer step of a new optimization. The engine applies
  // only when it fits the task (else Auto); an empty model name means the
  // catalog's default model.
  optimizerEngine: OptimizerChoice;
  optimizerTaskModel: ModelConfig;
  optimizerReflectionModel: ModelConfig;
}

export type AgentPreferencePatch = Partial<
  Pick<UserPrefs, "wizardCodeAssist" | "wizardSplitMode">
>;

const AGENT_PREFERENCE_FIELDS: Record<string, keyof AgentPreferencePatch> = {
  wizard_code_assist: "wizardCodeAssist",
  wizard_split_mode: "wizardSplitMode",
};

function parsePreferenceResult(value: unknown): Record<string, unknown> | null {
  if (typeof value === "string") {
    try {
      return parsePreferenceResult(JSON.parse(value));
    } catch {
      return null;
    }
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (record.result !== undefined) return parsePreferenceResult(record.result);
  const updates = record.updates;
  return updates && typeof updates === "object" && !Array.isArray(updates)
    ? (updates as Record<string, unknown>)
    : null;
}

export function parseAgentPreferencePatch(value: unknown): AgentPreferencePatch {
  const updates = parsePreferenceResult(value);
  if (!updates) return {};

  const patch: AgentPreferencePatch = {};
  for (const [wireKey, rawValue] of Object.entries(updates)) {
    const localKey = AGENT_PREFERENCE_FIELDS[wireKey];
    if (!localKey) continue;
    if (localKey === "wizardCodeAssist" && (rawValue === "auto" || rawValue === "manual")) {
      Object.assign(patch, { [localKey]: rawValue });
    } else if (localKey === "wizardSplitMode" && (rawValue === "auto" || rawValue === "manual")) {
      Object.assign(patch, { [localKey]: rawValue });
    }
  }
  return patch;
}

export const PREF_KEYS: Record<keyof UserPrefs, string> = {
  wizardCodeAssist: "app.prefs.wizard.code-assist",
  wizardSplitMode: "app.prefs.wizard.split-mode",
  agentTrustMode: "app.prefs.agent.trust-mode",
  agentCodeMode: "app.prefs.agent.code-mode",
  agentCodeModeConfirmed: "app.prefs.agent.code-mode-confirmed",
  agentCommandSandbox: "app.prefs.agent.command-sandbox",
  composerModel: "app.prefs.composer.model",
  composerEffort: "app.prefs.composer.effort",
  optimizerEngine: "app.prefs.optimizer.engine",
  optimizerTaskModel: "app.prefs.optimizer.task-model",
  optimizerReflectionModel: "app.prefs.optimizer.reflection-model",
};

export const DEFAULT_PREFS: UserPrefs = {
  wizardCodeAssist: "auto",
  wizardSplitMode: "auto",
  agentTrustMode: "supervised",
  agentCodeMode: false,
  agentCodeModeConfirmed: false,
  agentCommandSandbox: false,
  // The backend runs the catalog's best-value default, which moves with
  // live prices and benchmarks.
  composerModel: null,
  composerEffort: null,
  optimizerEngine: "auto",
  optimizerTaskModel: { name: "" },
  optimizerReflectionModel: { name: "" },
};

// `skynet.prefs.advanced-mode` and `skynet.prefs.expand-advanced` belonged to
// retired toggles (the second is now the server-side Expert level); a stale
// value in an old browser is simply ignored.
export function migrateLegacyPrefs(): void {
  /* No pending migrations. Kept so callers don't churn when one appears. */
}

export function readPref<K extends keyof UserPrefs>(key: K): UserPrefs[K] {
  if (typeof window === "undefined") return DEFAULT_PREFS[key];
  try {
    const raw = window.localStorage.getItem(PREF_KEYS[key]);
    if (raw == null) return DEFAULT_PREFS[key];
    const value: unknown = JSON.parse(raw);
    // A saved default can name a retired DSPy optimizer; it reads as Auto.
    if (key === "optimizerEngine")
      return (storedOptimizerChoice(value) ?? DEFAULT_PREFS.optimizerEngine) as UserPrefs[K];
    // A saved trust mode from before SKY-1293 reads as its new mode.
    if (key === "agentTrustMode" && typeof value === "string" && Object.hasOwn(LEGACY_CHAT_MODES, value))
      return LEGACY_CHAT_MODES[value as LegacyTrustMode] as UserPrefs[K];
    // The turn request takes only a boolean here, so a damaged value must not reach it.
    if (key === "agentCodeMode" || key === "agentCommandSandbox") return (value === true) as UserPrefs[K];
    return value as UserPrefs[K];
  } catch {
    return DEFAULT_PREFS[key];
  }
}

export function writePref<K extends keyof UserPrefs>(key: K, value: UserPrefs[K]): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(PREF_KEYS[key], JSON.stringify(value));
  } catch {
    /* noop */
  }
}

/**
 * The model and thinking level a new conversation starts on. The Mac app
 * (`local`) keeps the last pick a message used. The web app always starts on
 * the backend's best-value default, which moves with live prices.
 */
export function composerSeed(local: boolean): { model: string | null; effort: string | null } {
  if (!local) return { model: null, effort: null };
  return { model: readPref("composerModel"), effort: readPref("composerEffort") };
}

/** Keep a sent composer pick as the next seed; only the Mac app keeps one. */
export function rememberComposerPick(
  local: boolean,
  model: string | null,
  effort: string | null,
): void {
  if (!local) return;
  writePref("composerModel", model);
  writePref("composerEffort", effort);
}
