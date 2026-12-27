/** Tests for the agent turn-stats speed calculation. */

import assert from "node:assert/strict";
import test from "node:test";

import { outputTokensPerSecond, parseTurnStats, turnCostUsd } from "./turn-stats.ts";

test("uses the generation window when it is meaningfully long", () => {
  const rate = outputTokensPerSecond({ outputTokens: 1000, durationMs: 12_000, ttftMs: 2_000 });
  assert.equal(rate, 100);
});

test("falls back to total time when the generation window is tiny", () => {
  // 2,258 tokens, 18.8s to first token, 19.3s total: the 0.5s window would
  // report ~4,500 tok/s.
  const rate = outputTokensPerSecond({ outputTokens: 2258, durationMs: 19_300, ttftMs: 18_800 });
  assert.ok(rate !== null);
  assert.ok(Math.abs(rate - 2258 / 19.3) < 1e-9);
});

test("falls back to total time when ttft exceeds the duration", () => {
  const rate = outputTokensPerSecond({ outputTokens: 500, durationMs: 5_000, ttftMs: 6_000 });
  assert.equal(rate, 100);
});

test("uses total time when ttft is unknown", () => {
  const rate = outputTokensPerSecond({ outputTokens: 500, durationMs: 5_000, ttftMs: null });
  assert.equal(rate, 100);
});

test("counts the reply's own tokens, not side calls", () => {
  const rate = outputTokensPerSecond({
    outputTokens: 5_000,
    replyOutputTokens: 1_000,
    durationMs: 12_000,
    ttftMs: 2_000,
  });
  assert.equal(rate, 100);
});

test("returns null without output tokens or a duration", () => {
  assert.equal(outputTokensPerSecond({ outputTokens: 0, durationMs: 5_000, ttftMs: 1_000 }), null);
  assert.equal(outputTokensPerSecond({ outputTokens: 10, durationMs: null, ttftMs: null }), null);
  assert.equal(outputTokensPerSecond({ outputTokens: 10, durationMs: 0, ttftMs: null }), null);
  assert.equal(outputTokensPerSecond(null), null);
});

test("reads the part of the cost that a compaction took", () => {
  assert.equal(parseTurnStats({ cents: 3, compaction_cents: 1 })?.compactionCents, 1);
  assert.equal(parseTurnStats({ cents: 3 })?.compactionCents, undefined);
});

test("reads when the final answer started, and leaves it out when absent", () => {
  assert.equal(parseTurnStats({ final_answer_at: 1_700_000_000_000 })?.finalAnswerAt, 1_700_000_000_000);
  assert.equal("finalAnswerAt" in parseTurnStats({ ttft_ms: 5 })!, false);
});

test("reads the payer of a turn, and drops an account it does not know", () => {
  assert.deepEqual(parseTurnStats({ account: { kind: "own_key", provider: "openai", label: 7 } })?.account, {
    kind: "own_key",
    provider: "openai",
    id: null,
    label: null,
    name: null,
    email: null,
    plan: null,
  });
  assert.equal(parseTurnStats({ account: { kind: "cli", provider: "codex-cli", id: "a1" } })?.account?.id, "a1");
  for (const account of [undefined, null, "managed", { kind: "other" }]) {
    assert.equal(parseTurnStats({ account })?.account, null);
  }
});

test("the cost of a turn is the whole cost or unknown", () => {
  const cost = (raw: Record<string, unknown>) => turnCostUsd(parseTurnStats(raw));
  assert.equal(cost({ cents: 5, cost_partial: false }), 0.05);
  assert.equal(cost({ cents: 5, own_key_usd: 0.25, cost_partial: false }), 0.3);
  assert.equal(cost({ cents: 0, cost_partial: false }), 0);
  assert.equal(cost({ cents: 5, own_key_usd: 0.25, cost_partial: true }), null);
  assert.equal(cost({ cost_partial: false }), null);
  // A turn from before `cost_partial` stored 0 cents for an own key.
  assert.equal(cost({ cents: 0 }), null);
  assert.equal(cost({ cents: 5 }), 0.05);
});
