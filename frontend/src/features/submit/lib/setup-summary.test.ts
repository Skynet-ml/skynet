import assert from "node:assert/strict";
import { test } from "node:test";

import { closedSetupScreen, setupSummaryOf, type SetupSummaryInput } from "./setup-summary.ts";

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

test("a closed Setup tab reports the screen the tab opens on", () => {
  const screens = ["metric", "harden", "overview"];
  const live = { stored: true, syncing: false, screens };
  assert.equal(closedSetupScreen({ ...live, restored: false, saved: "harden" }), "metric");
  assert.equal(closedSetupScreen({ ...live, restored: true, saved: "harden" }), "harden");
  assert.equal(closedSetupScreen({ ...live, restored: true, saved: "brief" }), "metric");
  assert.equal(closedSetupScreen({ ...live, restored: true, saved: null }), "metric");
});

test("a closed Setup tab reports no screen without a loaded draft", () => {
  const screens = ["brief", "artifact"];
  assert.equal(closedSetupScreen({ stored: false, syncing: false, screens, restored: false, saved: null }), null);
  assert.equal(closedSetupScreen({ stored: true, syncing: true, screens, restored: false, saved: null }), null);
  assert.equal(closedSetupScreen({ stored: true, syncing: false, screens: [], restored: false, saved: null }), null);
});
