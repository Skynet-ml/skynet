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

const { runBudgetMode, planShareModel } = await import("./budget-pace.ts");

const share = (patch: Record<string, unknown> = {}) => ({
  cli: "codex" as const,
  limit: "weekly",
  percent: 20,
  used_percent: 5,
  stopped: false,
  ...patch,
});

test("a run with plan shares shows its shares, local or not", () => {
  const shares = [share()];
  assert.deepEqual(runBudgetMode({ plan_shares: shares }, true), { kind: "plan", shares });
  assert.deepEqual(runBudgetMode({ plan_shares: shares }, false), { kind: "plan", shares });
});

test("a This Mac run without plan shares has no limit", () => {
  assert.deepEqual(runBudgetMode({ plan_shares: [] }, true), { kind: "no_limit" });
  assert.deepEqual(runBudgetMode({}, true), { kind: "no_limit" });
  assert.deepEqual(runBudgetMode(null, true), { kind: "no_limit" });
});

test("a hosted run keeps its money limit", () => {
  assert.deepEqual(runBudgetMode({}, false), { kind: "money" });
  assert.deepEqual(runBudgetMode(undefined, false), { kind: "money" });
});

test("a model share names its model, a weekly share names none", () => {
  assert.equal(planShareModel(share({ limit: "model:opus" })), "opus");
  assert.equal(planShareModel(share()), null);
  assert.equal(planShareModel(share({ limit: "model:" })), null);
});
