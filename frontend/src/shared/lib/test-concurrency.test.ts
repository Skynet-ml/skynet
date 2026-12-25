import assert from "node:assert/strict";
import { it } from "node:test";

import { boundedConcurrency } from "../../../scripts/test-concurrency.mjs";

void it("runs as many test files as the machine has free CPUs", () => {
  assert.equal(boundedConcurrency(18, 17.8), 17, "an idle machine keeps the default of node");
  assert.equal(boundedConcurrency(18, 8.2), 8, "a busy machine runs fewer");
  assert.equal(boundedConcurrency(18, 0), 1, "an overloaded machine still runs one");
  assert.equal(
    boundedConcurrency(4, 50),
    3,
    "a process with few CPUs of a large machine keeps its limit",
  );
});
