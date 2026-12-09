import type { BlackboxHarness, BlackboxProposer } from "@/shared/types/api";
import { resolveOptimizer, type OptimizerChoice } from "@/shared/types/unified-run";

/**
 * Whether the run's proposer is a coding agent. Every engine runs its agent
 * steps as harness steps, so the harness limits the effort for each (SKY-1118).
 */
export function usesNativeProposer(choice: OptimizerChoice): boolean {
  return HARNESS_ENGINES.has(resolveOptimizer(choice));
}

const HARNESS_ENGINES: ReadonlySet<string> = new Set([
  "auto",
  "autoresearch",
  "gepa",
  "best_of_n",
  "shinka_evolve",
]);

/**
 * The default proposer settings: the effort fallback and the candidate
 * defaults. wizard-v2.ts keeps its own copy without `harness`, so change both.
 */
export const DEFAULT_PROPOSER: BlackboxProposer & { harness: BlackboxHarness } = {
  // The server default from SKY-1090; blackbox-harness.ts DEFAULT_HARNESS names it too.
  harness: "pi",
  max_candidates_per_iter: 3,
  ralph: true,
};

/**
 * The proposer picker's value. It stays empty until the user picks a harness,
 * so the picker shows a placeholder. Radix fires no change for the current
 * value, so a picker that showed Pi could never send a pick of Pi.
 */
export function harnessPickerValue(proposer: BlackboxProposer): BlackboxHarness | "" {
  return proposer.harness ?? "";
}

/** The harness picker's first item: no harness, so the repository proposer or the server default runs. */
export const HARNESS_DEFAULT_PICK = "default";

/**
 * The proposer after a harness pick. The default item drops `harness` and
 * `host_cli`, so the repository's `[proposer] entry` applies again (SKY-753).
 */
export function pickHarness(
  proposer: BlackboxProposer,
  value: BlackboxHarness | typeof HARNESS_DEFAULT_PICK,
): BlackboxProposer {
  if (value !== HARNESS_DEFAULT_PICK) return { ...proposer, harness: value };
  const { harness: _harness, host_cli: _hostCli, ...rest } = proposer;
  return rest;
}

/**
 * What the closed proposer header shows: the picked harness with its logo,
 * or the default text, because an unset harness is not sent: the repository's
 * `[proposer] entry` runs if it has one, else the server default (SKY-753).
 */
export function proposerHeader(
  proposer: BlackboxProposer,
): { harness: BlackboxHarness } | { labelKey: "submit.v2.optimizer.proposer.harness_default" } {
  return proposer.harness
    ? { harness: proposer.harness }
    : { labelKey: "submit.v2.optimizer.proposer.harness_default" };
}

/** Whether the resolved engine honours `budget.max_iterations`. */
export function supportsIterationLimit(choice: OptimizerChoice): boolean {
  return resolveOptimizer(choice) === "shinka_evolve";
}

/** Black-box Auto explores with three engines and then continues the leader: one scorer run each at least. */
export const AUTO_MIN_SCORER_RUNS = 4;

/** The smallest scorer-run budget the resolved optimizer can spend. */
export function minScorerRuns(choice: OptimizerChoice): number {
  return resolveOptimizer(choice) === "auto" ? AUTO_MIN_SCORER_RUNS : 1;
}
