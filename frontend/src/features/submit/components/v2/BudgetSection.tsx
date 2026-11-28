"use client";

import type { ModelConfig } from "@/shared/types/api";
import type { OptimizerChoice } from "@/shared/types/unified-run";
import { NumberInput } from "@/shared/ui/number-input";

import { useWizardV2 } from "../../hooks/use-unified-wizard";
import { aggregateTokenSource } from "../../lib/run-floor";
import { minScorerRuns, supportsIterationLimit } from "../../lib/engine-contract";
import { TotalBudgetCard } from "../TotalBudgetCard";
import { Field, StepCard } from "../blackbox/shared";
import { v2Msg } from "./ArtifactConfirmCard";

/**
 * Step 3's budget: how many scorer runs the optimizer may spend (an empty
 * field sets no run limit, so the spending limit stops the run, when there is one), the
 * iteration cap where the engine honours one, and the spending limit with
 * the least it can be. The score that ends the run early is `[outcome] target`
 * in ascent.toml.
 */
export function BudgetSection({ choice }: { choice: OptimizerChoice }) {
  const ctx = useWizardV2();
  const { state, patchOptimizer, guided } = ctx;
  const t = (key: string, params?: Record<string, string>) => v2Msg(key, guided, params);
  const { budget, taskModel, reflectionModel, extraReflectionModels } = state.optimizer;
  const minRuns = minScorerRuns(choice);
  const iterationLimit = supportsIterationLimit(choice);
  const patchBudget = (patch: Partial<typeof budget>) =>
    patchOptimizer({ budget: { ...budget, ...patch } });
  const models = [taskModel, reflectionModel, ...extraReflectionModels].filter(
    (model): model is ModelConfig => model != null,
  );

  return (
    <StepCard
      title={t("submit.v2.optimizer.budget.title")}
      description={t("submit.v2.optimizer.budget.desc")}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          label={t("submit.v2.optimizer.budget.max_runs")}
          htmlFor="v2-max-runs"
          tip="blackbox.config.budget_runs"
        >
          <NumberInput
            id="v2-max-runs"
            value={budget.max_scorer_runs ?? ""}
            onChange={(value) => patchBudget({ max_scorer_runs: value })}
            onClear={() => patchBudget({ max_scorer_runs: null })}
            min={minRuns}
            max={100000}
            step={10}
          />
          {budget.max_scorer_runs == null ? (
            <p className="text-xs text-muted-foreground">
              {/* With no spending limit either, no limit stops the run, so the text does not name one. */}
              {t(
                ctx.budgetUncapped
                  ? "submit.v2.optimizer.budget.no_run_limit_uncapped"
                  : "submit.v2.optimizer.budget.no_run_limit",
              )}
            </p>
          ) : (
            budget.max_scorer_runs < minRuns && (
              <p className="text-xs text-[var(--warning)]" role="status">
                {t("submit.v2.optimizer.budget.min_runs", { p1: String(minRuns) })}
              </p>
            )
          )}
        </Field>
        {iterationLimit && (
          <Field
            label={t("submit.v2.optimizer.budget.max_iterations")}
            htmlFor="v2-max-iterations"
            tip="blackbox.config.budget_iterations"
          >
            <NumberInput
              id="v2-max-iterations"
              value={budget.max_iterations ?? ""}
              onChange={(value) => patchBudget({ max_iterations: value })}
              onClear={() => patchBudget({ max_iterations: null })}
              min={1}
              max={1000}
            />
          </Field>
        )}
      </div>

      <TotalBudgetCard w={ctx} mode={aggregateTokenSource(models)} />
    </StepCard>
  );
}
