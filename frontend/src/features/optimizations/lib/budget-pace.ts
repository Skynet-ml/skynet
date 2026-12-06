/**
 * The run page's live budget line, read from the pace the worker reports
 * with the optimizer bar.
 *
 * A run has no upfront estimate. After its first scorer runs the worker
 * divides the run's spend by the runs done and says how many more the
 * budget left can fund; until then it is still calibrating.
 */

import type { ApiSource } from "@/shared/lib/api-route";
import type { OptimizationSummaryResponse } from "@/shared/types/api";

export type BudgetPaceLine =
  | { kind: "calibrating" }
  | { kind: "iterations"; count: number }
  | { kind: "evaluations"; count: number };

const count = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.floor(value) : null;

/** The line to show, or null when the run reports no pace (an older run, or no budget). */
export function budgetPaceLine(metrics: Record<string, unknown>): BudgetPaceLine | null {
  if (metrics.tqdm_budget_calibrating === true) return { kind: "calibrating" };
  if (metrics.tqdm_budget_calibrating !== false) return null;
  const iterations = count(metrics.tqdm_budget_iterations_left);
  if (iterations != null) return { kind: "iterations", count: iterations };
  const evaluations = count(metrics.tqdm_budget_evals_left);
  if (evaluations != null) return { kind: "evaluations", count: evaluations };
  return null;
}

/**
 * How a run's budget block reads. A This Mac run with no limit shows "No
 * limit". Every other run, also a capped This Mac run, keeps its money limit.
 * A capped This Mac run (`apiValue`) counts its calls at API value, since
 * the user's plan pays and the wallet charges nothing (SKY-1144).
 */
export type RunBudgetMode = { kind: "no_limit" } | { kind: "money"; apiValue: boolean };

/**
 * Pick the budget block for a run. The Mac app also shows hosted runs, and
 * those keep their money limit, also with no limit set. The run page passes
 * its `source`, since it does not tag its job with one.
 *
 * @param job The run.
 * @param localMode Whether the app runs on this Mac.
 * @param source Where the run lives; the run page always knows it.
 */
export function runBudgetMode(
  job: Pick<OptimizationSummaryResponse, "source" | "execution_budget" | "terminal_evidence">,
  localMode: boolean,
  source?: ApiSource,
): RunBudgetMode {
  if ((source ?? job.source) === "hosted" || !localMode) return { kind: "money", apiValue: false };
  const budget = job.execution_budget ?? job.terminal_evidence?.execution_budget;
  return budget == null || budget.uncapped ? { kind: "no_limit" } : { kind: "money", apiValue: true };
}
