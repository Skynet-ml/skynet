import assert from "node:assert/strict";
import { test } from "node:test";

import { setupSummaryOf, type SetupSummaryInput } from "./setup-summary.ts";

const base: SetupSummaryInput = {
  stored: true,
  syncing: false,
  title: "  My setup ",
  steps: ["task", "inputs", "optimizer", "metric"],
  current: "metric",
  stepIssue: () => null,
  maxCostCents: 2500,
  budgetUncapped: false,
};

test("a saved setup gives its title, the stepper's done count and its budget", () => {
  assert.deepEqual(setupSummaryOf(base), {
    title: "My setup",
    done: 3,
    total: 4,
    budgetCents: 2500,
    budgetUncapped: false,
  });
});

test("an uncapped setup says so apart from an unknown limit", () => {
  assert.deepEqual(setupSummaryOf({ ...base, budgetUncapped: true }), {
    title: "My setup",
    done: 3,
    total: 4,
    budgetCents: null,
    budgetUncapped: true,
  });
  const unknown = setupSummaryOf({ ...base, maxCostCents: null });
  assert.equal(unknown?.budgetCents, null);
  assert.equal(unknown?.budgetUncapped, false);
});

test("a chat with no saved draft, or a draft still loading, has no summary", () => {
  assert.equal(setupSummaryOf({ ...base, stored: false }), null);
  assert.equal(setupSummaryOf({ ...base, syncing: true }), null);
});
