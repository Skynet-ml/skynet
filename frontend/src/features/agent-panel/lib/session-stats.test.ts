import assert from "node:assert/strict";
import { test } from "node:test";

import type { ContextReport } from "@/shared/ui/agent/context-usage";
import type { AgentMessage, ChatCompaction } from "@/shared/ui/agent/types";

const { sessionStats } = await import("./session-stats.ts");

const compaction = (reason: "manual" | "threshold", cents: number): ChatCompaction => ({
  summary: "s".repeat(40),
  reason,
  summarizedTurns: 2,
  keptTurns: 1,
  tokensBefore: 0,
  tokensAfter: 0,
  cents,
  createdAt: "",
});
const stats = (cents: number, compactionCents?: number) =>
  ({ cents, compactionCents }) as AgentMessage["stats"];
const report = (usedTokens: number | null, contextWindow: number | null): ContextReport => ({
  usedTokens,
  contextWindow,
  inputTokens: null,
  cachedInputTokens: null,
  outputTokens: null,
  costUsd: null,
});

test("session stats count visible messages, tool calls, compactions and cost", () => {
  const messages: AgentMessage[] = [
    { role: "user", content: "hi" },
    {
      role: "assistant",
      content: "ok",
      stats: stats(10),
      toolCalls: [
        { tool: "read", status: "done" },
        { tool: "submit", status: "done" },
      ] as AgentMessage["toolCalls"],
    },
    { role: "user", content: "auto", hidden: true, compaction: compaction("threshold", 4) },
    { role: "assistant", content: "", stats: stats(5, 4) },
    { role: "user", content: "more", compaction: compaction("manual", 2) },
    { role: "user", content: "check the build", scheduled: { title: "Build" } },
  ];
  const s = sessionStats(messages, report(84_000, 200_000));
  assert.equal(s.userMessages, 2);
  assert.equal(s.assistantMessages, 1);
  assert.equal(s.toolCalls, 1);
  assert.equal(s.compactions, 2);
  // Each compaction counts once: its turn's stats leave out its cost.
  assert.equal(s.cents, 17);
  assert.equal(s.contextTokens, 84_000);
  assert.equal(s.contextWindow, 200_000);
});

test("the context comes only from the route's report, with no estimate", () => {
  const long: AgentMessage[] = [{ role: "user", content: "x".repeat(40_000) }];
  assert.equal(sessionStats(long, null).contextTokens, null);
  assert.equal(sessionStats(long, null).contextWindow, null);
  assert.equal(sessionStats(long, report(null, 200_000)).contextTokens, null);
});

test("an unknown or invalid window stays unknown, and the tokens still show", () => {
  assert.equal(sessionStats([], report(5_000, null)).contextWindow, null);
  assert.equal(sessionStats([], report(5_000, 0)).contextWindow, null);
  assert.equal(sessionStats([], report(5_000, 0)).contextTokens, 5_000);
});

test("a compaction counts also when its turn stopped before done", () => {
  const messages: AgentMessage[] = [
    { role: "user", content: "hi", compaction: compaction("threshold", 4) },
    { role: "assistant", content: "" },
  ];
  assert.equal(sessionStats(messages, null).cents, 4);
});

test("side cents on a message add a summary cost that no entry holds", () => {
  const messages: AgentMessage[] = [
    { role: "user", content: "hi", sideCents: 3 },
    { role: "assistant", content: "ok", stats: { cents: 5 } as AgentMessage["stats"] },
  ];
  assert.equal(sessionStats(messages, null).cents, 8);
});

test("the context total is the ring's: rows that add up to more than the reported total set it", () => {
  const usage: ContextReport = {
    ...report(10_000, 200_000),
    rows: [
      { id: "system_prompt", tokens: 9_000 },
      { id: "messages", tokens: 3_000 },
    ],
  };
  assert.equal(sessionStats([], usage).contextTokens, 12_000);
});
