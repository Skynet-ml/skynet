import test from "node:test";
import assert from "node:assert/strict";

import { CONTEXT_DOTS, breakdownLines, contextPanel, litDots } from "./context-usage.ts";

test("litDots rounds usage to the 16 dots", () => {
  assert.equal(CONTEXT_DOTS, 16);
  assert.equal(litDots(0), 0);
  assert.equal(litDots(3), 0);
  assert.equal(litDots(4), 1);
  assert.equal(litDots(50), 8);
  assert.equal(litDots(97), 16);
  assert.equal(litDots(100), 16);
});

test("breakdownLines lists input (with the cached part), output and cost, and skips unknown counts", () => {
  const counts = { inputTokens: 1200, cachedInputTokens: 800, outputTokens: 300, costUsd: 0.0123 };
  assert.deepEqual(breakdownLines(counts), [
    { line: "input_cached", tokens: 1200, cached: 800 },
    { line: "output", tokens: 300 },
    { line: "cost", usd: 0.0123 },
  ]);
  assert.deepEqual(breakdownLines({ ...counts, cachedInputTokens: 0, outputTokens: null, costUsd: null }), [
    { line: "input", tokens: 1200 },
  ]);
  assert.deepEqual(breakdownLines(null), []);
});

/** A report with no token or cost counts. */
const bare = { inputTokens: null, cachedInputTokens: null, outputTokens: null, costUsd: null };
/** A list of one-decimal percents as whole tenths, so float sums compare exactly. */
const tenths = (percents: Array<number | null>) => percents.reduce<number>((sum, p) => sum + Math.round((p as number) * 10), 0);

test("row percents have one decimal and add up to the used share and to 100.0", () => {
  // Each used row is 16.665%: rounding each alone gives 16.7 * 3 = 50.1, not the used 50.0.
  const panel = contextPanel({
    ...bare,
    usedTokens: 99_990,
    contextWindow: 200_000,
    bufferTokens: 33_000,
    rows: [
      { id: "system_prompt", tokens: 33_330 },
      { id: "builtin_tools", tokens: 33_330 },
      { id: "messages", tokens: 33_330 },
    ],
  })!;
  const percents = panel.rows.map((r) => r.percent);
  assert.equal(panel.percent, 50);
  assert.ok(percents.every((p) => Number((p as number).toFixed(1)) === p));
  assert.equal(tenths(percents.slice(0, 3)), 500);
  assert.equal(tenths(percents), 1000);
  assert.deepEqual(
    panel.rows.slice(3).map((r) => [r.id, r.percent]),
    [
      ["autocompact_buffer", 16.5],
      ["free_space", 33.5],
    ],
  );
});

test("a 4,200-token row in a 1M window is 0.4%", () => {
  const panel = contextPanel({
    ...bare,
    usedTokens: 104_200,
    contextWindow: 1_000_000,
    rows: [
      { id: "system_prompt", tokens: 4_200 },
      { id: "messages", tokens: 100_000 },
    ],
  })!;
  assert.equal(panel.rows.find((r) => r.id === "system_prompt")?.percent, 0.4);
  assert.equal(tenths(panel.rows.map((r) => r.percent)), 1000);
});

test("rows that add up to more than the reported total set the used total, so the window adds up to 100%", () => {
  const panel = contextPanel({
    ...bare,
    usedTokens: 50_000,
    contextWindow: 100_000,
    bufferTokens: 10_000,
    rows: [
      { id: "system_prompt", tokens: 20_000 },
      { id: "messages", tokens: 40_000 },
    ],
  })!;
  assert.equal(panel.used, 60_000);
  assert.equal(panel.percent, 60);
  assert.deepEqual(
    panel.rows.map((r) => [r.id, r.tokens, r.percent]),
    [
      ["messages", 40_000, 40],
      ["system_prompt", 20_000, 20],
      ["autocompact_buffer", 10_000, 10],
      ["free_space", 30_000, 30],
    ],
  );
  assert.equal(
    panel.rows.reduce((sum, r) => sum + r.tokens, 0),
    100_000,
  );
});

test("rows have no percent without a window", () => {
  const panel = contextPanel({
    usedTokens: 1_000,
    contextWindow: null,
    inputTokens: null,
    cachedInputTokens: null,
    outputTokens: null,
    costUsd: null,
  })!;
  assert.ok(panel.rows.every((r) => r.percent === null));
});

test("over the window the used-row percents add up to the capped 100%, with no buffer or free space", () => {
  const panel = contextPanel({
    usedTokens: 210_000,
    contextWindow: 200_000,
    bufferTokens: 33_000,
    rows: [
      { id: "system_prompt", tokens: 70_000 },
      { id: "builtin_tools", tokens: 70_000 },
      { id: "messages", tokens: 70_000 },
    ],
    inputTokens: null,
    cachedInputTokens: null,
    outputTokens: null,
    costUsd: null,
  })!;
  assert.equal(panel.percent, 100);
  assert.equal(panel.over, 10_000);
  assert.ok(!panel.rows.some((r) => r.id === "autocompact_buffer" || r.id === "free_space"));
  assert.equal(tenths(panel.rows.map((r) => r.percent)), 1000);
});
