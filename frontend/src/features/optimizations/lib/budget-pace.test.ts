import { test } from "node:test";
import assert from "node:assert/strict";

const { budgetPaceLine } = await import("./budget-pace.ts");

test("a run without a pace shows no budget line", () => {
  assert.equal(budgetPaceLine({}), null);
  assert.equal(budgetPaceLine({ tqdm_percent: 40 }), null);
});

test("the first scorer runs read as calibrating", () => {
  assert.deepEqual(budgetPaceLine({ tqdm_budget_calibrating: true }), { kind: "calibrating" });
});

test("a measured pace names the iterations left, else the evaluations", () => {
  assert.deepEqual(
    budgetPaceLine({
      tqdm_budget_calibrating: false,
      tqdm_budget_iterations_left: 6,
      tqdm_budget_evals_left: 64,
    }),
    { kind: "iterations", count: 6 },
  );
  assert.deepEqual(
    budgetPaceLine({
      tqdm_budget_calibrating: false,
      tqdm_budget_iterations_left: null,
      tqdm_budget_evals_left: 64,
    }),
    { kind: "evaluations", count: 64 },
  );
});

test("a pace without counts shows nothing rather than a guess", () => {
  assert.equal(
    budgetPaceLine({
      tqdm_budget_calibrating: false,
      tqdm_budget_iterations_left: null,
      tqdm_budget_evals_left: null,
    }),
    null,
  );
  assert.equal(
    budgetPaceLine({ tqdm_budget_calibrating: false, tqdm_budget_evals_left: -1 }),
    null,
  );
});

const { runBudgetMode } = await import("./budget-pace.ts");

const job = (patch: Record<string, unknown> = {}) => ({
  source: undefined,
  execution_budget: null,
  terminal_evidence: null,
  ...patch,
});

test("a This Mac run with no limit shows no limit", () => {
  assert.deepEqual(runBudgetMode(job(), true), { kind: "no_limit" });
  assert.deepEqual(runBudgetMode(job({ execution_budget: { uncapped: true } }), true), {
    kind: "no_limit",
  });
});

test("a capped This Mac run shows its money limit", () => {
  assert.deepEqual(runBudgetMode(job({ execution_budget: { uncapped: false } }), true), {
    kind: "money",
    apiValue: true,
  });
  assert.deepEqual(
    runBudgetMode(job({ terminal_evidence: { execution_budget: { uncapped: false } } }), true),
    { kind: "money", apiValue: true },
  );
});

test("a hosted run keeps its money limit", () => {
  const hosted = { kind: "money", apiValue: false };
  assert.deepEqual(runBudgetMode(job(), false), hosted);
  assert.deepEqual(runBudgetMode(job(), true, "hosted"), hosted);
  assert.deepEqual(runBudgetMode(job({ source: "hosted" }), true), hosted);
});
