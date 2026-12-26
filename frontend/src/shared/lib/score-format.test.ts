import assert from "node:assert/strict";
import { test } from "node:test";

import { formatBlackboxDelta, formatBlackboxScore, scoreDecimals } from "./score-format.ts";

/** Format every score at the decimals the group needs. */
function shown(...scores: number[]): string[] {
  const decimals = scoreDecimals(scores);
  return scores.map((score) => formatBlackboxScore(score, decimals));
}

test("a group of scores shows one number of decimals, the most that one of them needs", () => {
  assert.deepEqual(shown(0.55, 0.577, 0.9), ["0.550", "0.577", "0.900"]);
  assert.deepEqual(shown(0, 1), ["0", "1"]);
  assert.deepEqual(shown(1250, 900), ["1250", "900"]);
  assert.deepEqual(shown(-3.5, 2), ["-3.5", "2.0"]);
  assert.deepEqual(shown(0.3, 0.1 + 0.2), ["0.3", "0.3"]);
  assert.equal(scoreDecimals([null, undefined, Number.NaN]), 0);
});

test("two different scores do not look equal, and a small gain does not look like zero", () => {
  assert.deepEqual(shown(2 / 3, 0.5), ["0.6667", "0.5000"]);
  assert.deepEqual(shown(0.81231, 0.81234), ["0.81231", "0.81234"]);
  assert.equal(formatBlackboxDelta(0.00004, scoreDecimals([0.00004])), "+0.00004");
});

test("a gain keeps its sign and zero has none of its own", () => {
  assert.equal(formatBlackboxDelta(0.5, 3), "+0.500");
  assert.equal(formatBlackboxDelta(-0.5, 2), "-0.50");
  assert.equal(formatBlackboxDelta(-0.0001, 2), "+0.00");
  assert.equal(formatBlackboxDelta(0.5), "+0.5");
  assert.equal(formatBlackboxScore(null, 3), "—");
});
