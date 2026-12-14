import { msg } from "@/shared/lib/messages";
import type { BlackboxHarness, BlackboxProposer, ModelConfig } from "@/shared/types/api";

// The backend's BLACKBOX_HARNESSES in the same order, minus "custom": the
// wizard only offers the built-in harnesses, though the API still accepts it.
// It also leaves out "antigravity_cli": a subscription pick in the host CLI
// menu sets that harness (SKY-1217).
export const BLACKBOX_HARNESSES: readonly BlackboxHarness[] = [
  "pi",
  "codex",
  "opencode",
  "opencode_v2",
  "prime",
  "aider",
  "mini_swe_agent",
  "swe_agent",
  "openhands",
  "openhands_sdk",
  "qwen_code",
  "antigravity_sdk",
  "fabric",
  "terminus",
  "goose",
  "hermes",
  "eve",
  "grok_build",
  "deerflow",
  "cline",
  "kimi_code",
  "code_puppy",
];

/**
 * The harness the server runs when the request names none and the repository
 * has no `[proposer] entry`. The backend default is Pi from SKY-1090 on.
 */
export const DEFAULT_HARNESS: BlackboxHarness = "pi";

/**
 * Whether the picker's "no harness" choice means the default harness. The
 * default label hides when a host CLI is set or the repository has a
 * `[proposer] entry` command, under every engine. The backend accepts that
 * command for a single run of every engine that runs harness steps
 * (`runs_harness_step` in `loop_tools.py`) and refuses it for an Auto run.
 */
export function showsDefaultHarness(
  proposer: Pick<BlackboxProposer, "host_cli">,
  proposerCommand: readonly string[] | null,
): boolean {
  return !proposer.host_cli && !proposerCommand?.length;
}

// Each harness module's `supported_efforts` in the backend. A harness that is
// not listed declares none, which the backend reads as "every level".
const HARNESS_EFFORTS: Partial<Record<BlackboxHarness, readonly string[]>> = {
  pi: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  codex: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  opencode_v2: ["low", "medium", "high"],
  prime: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  mini_swe_agent: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  swe_agent: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  openhands: ["none", "minimal", "low", "medium", "high", "xhigh"],
  openhands_sdk: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  qwen_code: ["none", "low", "medium", "high", "xhigh", "max"],
  antigravity_sdk: ["minimal", "low", "medium", "high", "xhigh"],
  fabric: ["none", "minimal", "low", "medium", "high", "xhigh"],
  terminus: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  goose: ["none", "low", "medium", "high", "max"],
  hermes: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  eve: ["none", "minimal", "low", "medium", "high", "xhigh"],
  grok_build: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  cline: ["none", "low", "medium", "high", "xhigh"],
  kimi_code: ["low", "medium", "high", "xhigh", "max"],
  code_puppy: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  // claude_code takes no effort level (SKY-1218), so a Claude subscription pick drops it.
  claude_code: [],
};

/** The effort levels a harness accepts; `null` when it accepts every level. */
export function harnessEfforts(harness: BlackboxHarness): readonly string[] | null {
  return HARNESS_EFFORTS[harness] ?? null;
}

/**
 * The harness that limits the reflection model's effort: the proposer harness
 * when a native engine runs it, `null` for a host CLI (it takes every level)
 * or an engine without a native proposer.
 */
export function effortHarness(
  proposer: { harness: BlackboxHarness; host_cli?: string | null },
  nativeProposer: boolean,
): BlackboxHarness | null {
  return nativeProposer && !proposer.host_cli ? proposer.harness : null;
}

/**
 * The config without a reasoning effort the harness refuses, so the run keeps
 * the harness default instead of failing at submit.
 */
export function keepHarnessEffort(config: ModelConfig, harness: BlackboxHarness): ModelConfig {
  const levels = harnessEfforts(harness);
  const effort = config.extra?.reasoning_effort;
  if (!levels || typeof effort !== "string" || levels.includes(effort)) return config;
  const { reasoning_effort: _dropped, ...extra } = config.extra ?? {};
  return { ...config, extra: Object.keys(extra).length ? extra : undefined };
}

// The harnesses that only a subscription pick sets; the picker leaves them out,
// but they have catalog labels (SKY-1217, SKY-1218).
const SUBSCRIPTION_ONLY_HARNESSES: readonly string[] = ["antigravity_cli", "claude_code"];

// Stored runs may name a harness Skynet no longer offers; those show their raw
// id instead of a catalog label.
export function harnessLabel(harness: string): string {
  return harness === "custom" ||
    SUBSCRIPTION_ONLY_HARNESSES.includes(harness) ||
    BLACKBOX_HARNESSES.includes(harness as BlackboxHarness)
    ? msg(`submit.blackbox.start.harness.${harness as BlackboxHarness}`)
    : harness;
}
