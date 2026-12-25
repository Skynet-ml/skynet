/*
 * node --test cannot load .tsx, so this runs through jiti (BudgetSection.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import Module, { createRequire, registerHooks } from "node:module";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import { initialWizardV2State, type WizardV2State } from "../../lib/wizard-v2";

// Node cannot load the model picker's stylesheet.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});
// The screen reads the wizard through its context hook. jiti shares Node's module cache, so a cache entry
// for the hook's file hands the screen a plain state without the whole wizard provider.
const wizardHook = fileURLToPath(new URL("../../hooks/use-unified-wizard.tsx", import.meta.url));
const fakeHook = new Module(wizardHook);
fakeHook.filename = wizardHook;
fakeHook.loaded = true;
const wizard = () => (globalThis as { __budgetWizard?: unknown }).__budgetWizard;
fakeHook.exports = { useWizardV2: wizard, useWizardV2Shell: wizard };
createRequire(import.meta.url).cache[wizardHook] = fakeHook;
(globalThis as { React?: typeof React }).React = React;
const { ExecutionBudgetProvider } = await import("../../hooks/use-execution-budget");
const { BudgetSection } = await import("./BudgetSection");

function render(state: WizardV2State, extra: Record<string, unknown> = {}): string {
  setClientLocale("en");
  (globalThis as { __budgetWizard?: unknown }).__budgetWizard = {
    state,
    guided: false,
    patchOptimizer: () => {},
    runFloor: null,
    maxCostCents: state.optimizer.maxCostCents,
    setMaxCostCents: () => {},
    budgetUncapped: state.optimizer.budgetUncapped,
    setBudgetUncapped: () => {},
    balanceCents: null,
    localRun: false,
    ...extra,
  };
  return renderToStaticMarkup(
    <TooltipProvider>
      <ExecutionBudgetProvider>
        <BudgetSection choice={state.optimizer.choice} />
      </ExecutionBudgetProvider>
    </TooltipProvider>,
  );
}

void describe("BudgetSection", () => {
  void it("shows a fresh run's empty scorer-run field as no run limit (SKY-1032)", () => {
    const html = render(initialWizardV2State("expert"));
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.match(html, /submit\.v2\.optimizer\.budget\.no_run_limit</);
    assert.match(html, /id="v2-max-runs"[^>]*value=""/);
  });

  void it("does not name a spending limit when the run has no spending limit either", () => {
    const state = initialWizardV2State("expert");
    const html = render({ ...state, optimizer: { ...state.optimizer, budgetUncapped: true } });
    assert.match(html, /submit\.v2\.optimizer\.budget\.no_run_limit_uncapped</);
    assert.doesNotMatch(html, /submit\.v2\.optimizer\.budget\.no_run_limit</);
  });

  void it("shows a set scorer-run cap and no no-limit text", () => {
    const html = render(initialWizardV2State("expert", 50));
    assert.doesNotMatch(html, /submit\.v2\.optimizer\.budget\.no_run_limit/);
    assert.match(html, /id="v2-max-runs"[^>]*value="50"/);
  });

  void it("puts the scorer-run and iteration fields in a closed Advanced section", () => {
    const html = render(initialWizardV2State("expert"));
    assert.match(html, /submit\.budget\.advanced</);
    assert.match(html, /aria-expanded="false"/);
    // The spending limit card comes before the Advanced section.
    assert.match(html, /id="totalBudgetInput"/);
    assert.ok(html.indexOf("totalBudgetInput") < html.indexOf("submit.budget.advanced"));
  });

  void it("shows the usage limit card for a This Mac run", () => {
    const html = render(initialWizardV2State("expert"), { localRun: true });
    assert.match(html, /submit\.budget\.local_label</);
    assert.match(html, /id="totalBudgetInput"/);
  });

  void it("warns when the scorer-run limit is below one Best-of-N attempt, with Advanced closed", () => {
    const start = initialWizardV2State("expert", 20);
    const withCases = (needsData: boolean, maxRuns: number): WizardV2State => ({
      ...start,
      task: { ...start.task, needsData },
      inputs: {
        ...start.inputs,
        mode: "pairs",
        sourceDatasetId: "set",
        rowCount: 100,
        split: { train: 0.5, val: 0.25, test: 0.25 },
      },
      optimizer: {
        ...start.optimizer,
        choice: "best_of_n",
        budget: { ...start.optimizer.budget, max_scorer_runs: maxRuns },
      },
    });
    const warning = /role="status">submit\.v2\.optimizer\.budget\.min_runs_cases</;
    const low = render(withCases(true, 49));
    assert.match(low, warning);
    assert.match(low, /aria-expanded="false"/);
    assert.ok(low.indexOf("min_runs_cases") > low.indexOf('id="v2-max-runs"'));
    assert.doesNotMatch(render(withCases(true, 50)), warning);
    // The repository holds its own cases, so the wizard does not know the count.
    assert.doesNotMatch(render(withCases(false, 1)), warning);
  });
});
