import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const unifiedRunUrl = new URL("../../../shared/types/unified-run.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/types/unified-run") return { shortCircuit: true, url: unifiedRunUrl };
    return nextResolve(specifier, context);
  },
});

const {
  AUTO_MIN_SCORER_RUNS,
  DEFAULT_PROPOSER,
  minScorerRuns,
  supportsIterationLimit,
  usesNativeProposer,
} = await import("./engine-contract.ts");
const { BLACKBOX_OPTIMIZERS } = await import(unifiedRunUrl);

test("iteration limits apply only to a version-capped engine", () => {
  assert.equal(supportsIterationLimit("shinka_evolve"), true);
  for (const choice of ["gepa", "best_of_n", "autoresearch", "auto"] as const) {
    assert.equal(supportsIterationLimit(choice), false);
  }
});

test("coding-agent proposers: Auto and every engine that runs harness steps (SKY-1118)", () => {
  for (const choice of ["auto", "autoresearch", "gepa", "best_of_n", "shinka_evolve"] as const) {
    assert.equal(usesNativeProposer(choice), true);
  }
});

test("black-box Auto's minimum budget covers three lanes plus the continuation", () => {
  assert.equal(AUTO_MIN_SCORER_RUNS, 4);
  assert.equal(minScorerRuns("auto"), AUTO_MIN_SCORER_RUNS);
  for (const choice of BLACKBOX_OPTIMIZERS) assert.equal(minScorerRuns(choice), 1);
});

test("Best-of-N needs one scorer run for each training case", () => {
  assert.equal(minScorerRuns("best_of_n", 40), 40);
  for (const choice of ["gepa", "autoresearch", "shinka_evolve"] as const) {
    assert.equal(minScorerRuns(choice, 40), 1);
  }
  assert.equal(minScorerRuns("auto", 40), AUTO_MIN_SCORER_RUNS);
});

test("the proposer sets no tool-call cap and no no-score time", () => {
  assert.deepEqual(DEFAULT_PROPOSER, { harness: "pi", max_candidates_per_iter: 3, ralph: true });
});
