import assert from "node:assert/strict";
import { test } from "node:test";

import { formatSplits, parseSplits } from "./terminal-splits.ts";

test("a tab's ref keeps its split shells", () => {
  const splits = { direction: "v", shells: [99, 97], own: true } as const;
  assert.equal(formatSplits(splits), "v:99,97");
  assert.deepEqual(parseSplits("v:99,97"), splits);
  assert.equal(formatSplits({ direction: "h", shells: [], own: true }), null);
});

test("a broken ref is one shell alone, and no ref gives more than four shells", () => {
  for (const ref of [null, "", "99", "x:99", "h:", "h:100", "h:1,,2", "H:", "H:0"])
    assert.deepEqual(parseSplits(ref), { direction: "h", shells: [], own: true });
  assert.deepEqual(parseSplits("h:0,9,9,8,7,6").shells, [9, 8, 7]);
});

test("a ref keeps that the tab's own shell is closed, only while another shell shows", () => {
  const splits = { direction: "v", shells: [99], own: false } as const;
  assert.equal(formatSplits(splits), "V:99");
  assert.deepEqual(parseSplits("V:99"), splits);
  assert.equal(formatSplits({ ...splits, shells: [] }), null);
});
