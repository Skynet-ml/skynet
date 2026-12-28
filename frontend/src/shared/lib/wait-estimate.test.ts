/** Tests for the wait estimates that this device learns. */

import assert from "node:assert/strict";
import test from "node:test";

import { estimatedProgress, expectedWait, rememberWait } from "./wait-estimate.ts";

test("the bar starts empty, reads about 80% at the estimate, and never fills", () => {
  assert.equal(estimatedProgress(0, 10_000), 0);
  assert.equal(estimatedProgress(5_000, 0), 0);
  const atEstimate = estimatedProgress(10_000, 10_000);
  assert.ok(atEstimate > 0.75 && atEstimate < 0.85, `at the estimate ${atEstimate}`);
  assert.ok(estimatedProgress(60_000, 10_000) < 1);
  let last = 0;
  for (let t = 0; t <= 60_000; t += 500) {
    const p = estimatedProgress(t, 10_000);
    assert.ok(p >= last, "the bar only grows");
    last = p;
  }
});

test("the estimate is the middle of the last five waits of the same key", () => {
  assert.equal(expectedWait("scan"), null, "no history gives no estimate");
  for (const ms of [90_000, 4_000, 6_000, 5_000, 60_000, 7_000]) rememberWait("scan", ms);
  assert.equal(expectedWait("scan"), 6_000, "one slow or old wait does not move it");
  assert.equal(expectedWait("other"), null);
});

test("a known size scales the estimate", () => {
  rememberWait("upload", 2_000, 100);
  assert.equal(expectedWait("upload", 400), 8_000);
  assert.equal(expectedWait("upload", 0), null);
});

test("a wait without a duration or a size is not kept", () => {
  rememberWait("empty", 0);
  rememberWait("empty", 5_000, 0);
  assert.equal(expectedWait("empty"), null);
});
