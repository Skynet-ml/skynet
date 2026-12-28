/** Tests for the compaction time estimate. */

import assert from "node:assert/strict";
import test from "node:test";

import { compactionEstimateMs } from "./compaction-progress.ts";

test("a longer chat takes longer, up to the summary ceiling", () => {
  const short = compactionEstimateMs(4_000);
  const long = compactionEstimateMs(40_000);
  assert.ok(short >= 2000 && short < 6000, `short chat ${short} ms`);
  assert.ok(long > short);
  assert.equal(
    compactionEstimateMs(4_000_000),
    compactionEstimateMs(400_000),
    "the summary has a ceiling",
  );
  assert.equal(compactionEstimateMs(-5), 2000);
});
