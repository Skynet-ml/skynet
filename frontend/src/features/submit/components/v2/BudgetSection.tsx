"use client";

import { useState } from "react";

import type { ModelConfig } from "@/shared/types/api";
import type { OptimizerChoice } from "@/shared/types/unified-run";
import { NumberInput } from "@/shared/ui/number-input";

import { useWizardV2, useWizardV2Shell } from "../../hooks/use-unified-wizard";
import { runOptimizer } from "../../lib/run-cli";
import { aggregateTokenSource } from "../../lib/run-floor";
import { minScorerRuns, supportsIterationLimit } from "../../lib/engine-contract";
import { Disclosure } from "@/shared/ui/disclosure";
import { TotalBudgetCard } from "../TotalBudgetCard";
import { Field } from "../blackbox/shared";
import { v2Msg } from "./ArtifactConfirmCard";

/**
 * Step 3's budget. The main limit comes first: the spending limit with the
 * least it can be for a Remote run, or the API-value usage limit for a This
 * Mac run. Under "Advanced" sit how many scorer runs the optimizer may spend
 * (an empty field sets no run limit, so the main limit stops the run, when
 * there is one) and the iteration cap where the engine honours one. The
 * score that ends the run early is `[outcome] target` in ascent.toml.
 */
export function BudgetSection({ choice }: { choice: OptimizerChoice }) {
  const ctx = useWizardV2();
  const { runSource } = useWizardV2Shell();
  const { state, patchOptimizer, guided } = ctx;
  const t = (key: string, params?: Record<string, string>) => v2Msg(key, guided, params);
  const { budget } = state.optimizer;
  // A hosted run uses no CLI, so it keeps each model of the setup.
  const { taskModel, reflectionModel, extraReflectionModels } =
    runSource === "hosted" ? state.optimizer : runOptimizer(state.optimizer);
  const minRuns = minScorerRuns(choice);
  const iterationLimit = supportsIterationLimit(choice);
  const patchBudget = (patch: Partial<typeof budget>) =>
    patchOptimizer({ budget: { ...budget, ...patch } });
  const models = [taskModel, reflectionModel, ...extraReflectionModels].filter(
    (model): model is ModelConfig => model != null,
  );
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const noMainLimit = ctx.budgetUncapped;

  return (
    <div className="relative space-y-5">
      {/* With no API model nothing has a price, so a limit in money stops nothing. */}
      {!ctx.noApiModels && <TotalBudgetCard w={ctx} mode={aggregateTokenSource(models)} />}

      <Disclosure
        id="v2-budget-advanced"
        label={t("submit.budget.advanced")}
        open={advancedOpen}
        onOpenChange={setAdvancedOpen}
      >
        <div className="grid gap-4 pt-2 sm:grid-cols-2">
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
                  noMainLimit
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
      </Disclosure>
    </div>
  );
}
