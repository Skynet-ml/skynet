import assert from "node:assert/strict";
import test from "node:test";

import { liveContextReport } from "./live-context.ts";

const numbers = { contextWindow: null, inputTokens: null, cachedInputTokens: null, outputTokens: null, costUsd: null };
const full = {
  ...numbers,
  usedTokens: 100,
  contextWindow: 1000,
  costUsd: 0.5,
  autoCompactThreshold: 900,
  rows: [{ id: "tools", tokens: 40 }],
};

test("a mid-turn report moves the count and keeps the cost, the limits and the rows", () => {
  assert.deepEqual(liveContextReport(full, { ...numbers, usedTokens: 150 }), { ...full, usedTokens: 150 });
});

test("the count method stays with the rows it describes", () => {
  const estimated = { ...full, countMethod: "estimate" as const };
  const vendor = { ...numbers, countMethod: "vendor" as const };
  assert.equal(liveContextReport(estimated, { ...vendor, usedTokens: 150 }).countMethod, "estimate");
  assert.equal(liveContextReport(estimated, { ...vendor, usedTokens: 20 }).countMethod, "vendor");
  assert.equal(liveContextReport(estimated, { ...numbers, usedTokens: 20 }).countMethod, undefined);
});

test("rows from before a compaction go, and a first report stands alone", () => {
  const live = { ...numbers, usedTokens: 20 };
  assert.equal(liveContextReport(full, live).rows, undefined);
  assert.equal(liveContextReport(null, live), live);
});
