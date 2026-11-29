/**
 * The run page's live budget line, read from the pace the worker reports
 * with the optimizer bar.
 *
 * A run has no upfront estimate. After its first scorer runs the worker
 * divides the run's spend by the runs done and says how many more the
 * budget left can fund; until then it is still calibrating.
 */

import type { JobExecutionBudget, PlanShare } from "@/shared/types/execution-budget";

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
 * How a run's budget block reads. A This Mac run draws on the user's CLI plan,
 * so it shows its plan shares, or "No limit" when it has none, and never a
 * money limit. Every other run keeps its money limit.
 */
export type RunBudgetMode =
  | { kind: "plan"; shares: PlanShare[] }
  | { kind: "no_limit" }
  | { kind: "money" };

/**
 * Pick the budget block for a run.
 *
 * @param budget The run's execution budget, or none.
 * @param localRun Whether the run runs on this Mac.
 */
export function runBudgetMode(
  budget: Pick<JobExecutionBudget, "plan_shares"> | null | undefined,
  localRun: boolean,
): RunBudgetMode {
  const shares = budget?.plan_shares ?? [];
  if (shares.length > 0) return { kind: "plan", shares };
  return localRun ? { kind: "no_limit" } : { kind: "money" };
}

/** The model a share limits, or null for the plan's whole weekly limit. */
export function planShareModel(share: Pick<PlanShare, "limit">): string | null {
  return share.limit.startsWith("model:") ? share.limit.slice("model:".length) || null : null;
}
