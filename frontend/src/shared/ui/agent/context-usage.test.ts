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

test("row percents are whole and add up to the header's percent and to the window", () => {
  // Each used row is 16.665%: rounding each alone gives 17 + 17 + 17 = 51, not the header's 50.
  const panel = contextPanel({
    usedTokens: 99_990,
    contextWindow: 200_000,
    bufferTokens: 33_000,
    rows: [
      { id: "system_prompt", tokens: 33_330 },
      { id: "builtin_tools", tokens: 33_330 },
      { id: "messages", tokens: 33_330 },
    ],
    inputTokens: null,
    cachedInputTokens: null,
    outputTokens: null,
    costUsd: null,
  })!;
  const percents = panel.rows.map((r) => r.percent as number);
  assert.equal(panel.percent, 50);
  assert.ok(percents.every(Number.isInteger));
  assert.equal(percents.slice(0, 3).reduce((a, b) => a + b, 0), panel.percent);
  assert.equal(percents.reduce((a, b) => a + b, 0), 100);
  assert.deepEqual(
    panel.rows.slice(3).map((r) => [r.id, r.percent]),
    [
      ["autocompact_buffer", 16],
      ["free_space", 34],
    ],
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
  assert.equal(
    panel.rows.reduce((sum, r) => sum + (r.percent as number), 0),
    100,
  );
});
