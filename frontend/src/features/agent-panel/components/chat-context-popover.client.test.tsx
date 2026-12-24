/*
 * The context popover's logic and body. chat-context-usage.client.test.tsx
 * imports this file, so its jsdom and catalog are in place and both run in
 * `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";

import {
  barSegments,
  contextLevel,
  contextPanel,
  toneColor,
  type ContextReport,
} from "@/shared/ui/agent/context-usage";
import { dispatchGeneralistEvent } from "../lib/stream-events";
import type { GeneralistAgentHandlers } from "../lib/stream";

const { createRoot } = await import("react-dom/client");
const { ChatContextPopover, contextRowLabel } = await import("./ChatContextPopover");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

const report = (over: Partial<ContextReport> = {}): ContextReport => ({
  usedTokens: 50_000,
  contextWindow: 200_000,
  autoCompactThreshold: 167_000,
  bufferTokens: 33_000,
  rows: [
    { id: "system_prompt", tokens: 4_000 },
    { id: "builtin_tools", tokens: 10_000 },
    { id: "skills", tokens: 0 },
    { id: "messages", tokens: 36_000 },
  ],
  inputTokens: null,
  cachedInputTokens: null,
  outputTokens: null,
  costUsd: null,
  ...over,
});

const ids = (r: ContextReport) => contextPanel(r)!.rows.map((row) => row.id);

void test("rows: used rows largest first, then the buffer, then free space; 0-token rows hide", () => {
  const panel = contextPanel(report())!;
  assert.deepEqual(
    panel.rows.map((r) => [r.id, r.tokens]),
    [
      ["messages", 36_000],
      ["builtin_tools", 10_000],
      ["system_prompt", 4_000],
      ["autocompact_buffer", 33_000],
      ["free_space", 117_000],
    ],
  );
  assert.equal(panel.percent, 25);
  assert.equal(panel.rows[0]!.share, 0.18);
});

void test("tokens the rows do not cover go to Messages", () => {
  const panel = contextPanel(report({ rows: [{ id: "system_prompt", tokens: 4_000 }] }))!;
  assert.deepEqual(
    panel.rows.slice(0, 2).map((r) => [r.id, r.tokens]),
    [
      ["messages", 46_000],
      ["system_prompt", 4_000],
    ],
  );
});

void test("total-only mode: a route with no split gives one total row", () => {
  const panel = contextPanel(report({ rows: [], autoCompactThreshold: null, bufferTokens: null }))!;
  assert.deepEqual(
    panel.rows.map((r) => r.id),
    ["cli_context", "free_space"],
  );
  assert.equal(panel.autoCompact, null);
});

void test("an unknown window gives tokens with no percent, no buffer and no free space", () => {
  const panel = contextPanel(report({ contextWindow: null, autoCompactThreshold: null }))!;
  assert.equal(panel.percent, null);
  assert.equal(panel.window, null);
  assert.equal(panel.over, 0);
  assert.deepEqual(ids(report({ contextWindow: null, autoCompactThreshold: null })), [
    "messages",
    "builtin_tools",
    "system_prompt",
  ]);
  assert.ok(panel.rows.every((r) => r.share === null));
});

void test("no report total gives no panel", () => {
  assert.equal(contextPanel(null), null);
  assert.equal(contextPanel(report({ usedTokens: null })), null);
});

void test("thresholds: warning from 75%, critical from 90%, and the overflow over the window", () => {
  assert.equal(contextLevel(74), "normal");
  assert.equal(contextLevel(75), "warning");
  assert.equal(contextLevel(89), "warning");
  assert.equal(contextLevel(90), "critical");
  const over = contextPanel(report({ usedTokens: 210_000, rows: [] }))!;
  assert.equal(over.percent, 100);
  assert.equal(over.level, "critical");
  assert.equal(over.over, 10_000);
  assert.ok(!over.rows.some((r) => r.id === "free_space" || r.id === "autocompact_buffer"));
});

void test("auto-compact line: soon within 30,000 of the threshold, else the distance", () => {
  assert.deepEqual(contextPanel(report())!.autoCompact, { soon: false, tokens: 117_000 });
  assert.deepEqual(contextPanel(report({ usedTokens: 137_000, rows: [] }))!.autoCompact, {
    soon: true,
  });
  assert.deepEqual(contextPanel(report({ usedTokens: 136_999, rows: [] }))!.autoCompact, {
    soon: false,
    tokens: 30_001,
  });
  // The buffer alone also gives the threshold.
  assert.deepEqual(contextPanel(report({ autoCompactThreshold: null }))!.autoCompact, {
    soon: false,
    tokens: 117_000,
  });
});

void test("the bar folds rows past six segments into one Other segment", () => {
  const rows = [
    "system_prompt",
    "builtin_tools",
    "connector_tools",
    "connector_instructions",
    "skills",
    "memory_files",
  ].map((id, i) => ({ id, tokens: 1_000 * (i + 1) }));
  const panel = contextPanel(report({ usedTokens: 40_000, rows }))!;
  assert.equal(panel.rows.length, 9);
  const segments = barSegments(panel.rows);
  assert.equal(segments.length, 6);
  assert.deepEqual(
    segments.map((s) => s.id),
    ["messages", "memory_files", "skills", "other", "autocompact_buffer", "free_space"],
  );
  assert.equal(segments[3]!.tokens, 1_000 + 2_000 + 3_000 + 4_000);
  assert.equal(segments[3]!.tone, "other");
  assert.notEqual(
    toneColor(segments[3]!.tone),
    toneColor(segments[4]!.tone),
    "Other and the buffer differ",
  );
  assert.equal(barSegments(contextPanel(report())!.rows).length, 5);
});

void test("an unknown row id still renders, with its id as words", () => {
  const panel = contextPanel(report({ rows: [{ id: "web_cache", tokens: 2_000 }] }))!;
  assert.ok(panel.rows.some((r) => r.id === "web_cache"));
  assert.equal(contextRowLabel("web_cache"), "Web cache");
  assert.equal(contextRowLabel("memory_files"), "Memory files");
  // Claude Code's "Custom agents" category has its own catalog label.
  assert.equal(contextRowLabel("custom_agents"), "Custom agents");
});

void test("stream-events reads the context_usage contract, and drops bad rows", () => {
  let got: unknown = null;
  const handlers = {
    onDone: () => {},
    onError: () => {},
    onContextUsage: (u: unknown) => (got = u),
  };
  dispatchGeneralistEvent(
    handlers as unknown as GeneralistAgentHandlers,
    "context_usage",
    {
      type: "context_usage",
      used_tokens: 50_000,
      context_window: 200_000,
      auto_compact_threshold: 167_000,
      buffer_tokens: 33_000,
      rows: [
        { id: "messages", tokens: 40_000 },
        { id: "", tokens: 1 },
        { id: "skills", tokens: "x" },
        null,
      ],
      input_tokens: 49_000,
      cached_input_tokens: 40_000,
      output_tokens: 1_000,
      cost_usd: 0.05,
    },
    () => "",
  );
  assert.deepEqual(got, {
    usedTokens: 50_000,
    contextWindow: 200_000,
    autoCompactThreshold: 167_000,
    bufferTokens: 33_000,
    rows: [{ id: "messages", tokens: 40_000 }],
    inputTokens: 49_000,
    cachedInputTokens: 40_000,
    outputTokens: 1_000,
    costUsd: 0.05,
  });
  // A CLI route without a split.
  dispatchGeneralistEvent(
    handlers as unknown as GeneralistAgentHandlers,
    "context_usage",
    { used_tokens: 9_000, cached_input_tokens: 5, cost_usd: 0.01 },
    () => "",
  );
  const cli = got as ContextReport;
  assert.equal(cli.rows, undefined);
  assert.deepEqual(
    contextPanel(cli)!.rows.map((r) => r.id),
    ["cli_context"],
  );
  assert.equal(cli.contextWindow, null);
  assert.equal(cli.cachedInputTokens, 5);
  assert.equal(cli.costUsd, 0.01);
});

/** Render the popover body; returns its text getters and a cleanup. */
async function renderPopover(props: React.ComponentProps<typeof ChatContextPopover>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ChatContextPopover {...props} />
      </TooltipProvider>,
    ),
  );
  const q = (id: string) => container.querySelector(`[data-testid=${id}]`);
  return {
    q,
    cleanup: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const controls = (over = {}) => ({
  onCompact: () => {},
  blocked: null,
  compacting: false,
  lastCompactedAt: null,
  ...over,
});

void test("the popover shows the header, the auto-compact line and no compact button under 50%", async () => {
  const { q, cleanup } = await renderPopover({
    panel: contextPanel(report())!,
    compact: controls(),
  });
  assert.equal(q("context-percent")?.textContent, "25%");
  assert.equal(q("context-input")?.textContent, "Input50K");
  // No output count reported: no output line.
  assert.equal(q("context-output"), null);
  assert.equal(q("context-autocompact")?.textContent, "120K until auto-compact");
  assert.equal(q("context-compact"), null);
  await cleanup();
});

void test("row percents show one decimal: a 4,200-token row in a 1M window reads 0.4%", async () => {
  const panel = contextPanel(
    report({
      usedTokens: 104_200,
      contextWindow: 1_000_000,
      autoCompactThreshold: null,
      bufferTokens: null,
      rows: [
        { id: "system_prompt", tokens: 4_200 },
        { id: "messages", tokens: 100_000 },
      ],
    }),
  )!;
  const { q, cleanup } = await renderPopover({ panel });
  const row = q("context-row")?.parentElement?.querySelector("[data-row=system_prompt]");
  assert.match(row?.textContent ?? "", /0\.4%$/);
  const messages = q("context-row")?.parentElement?.querySelector("[data-row=messages]");
  assert.match(messages?.textContent ?? "", /10\.0%$/);
  await cleanup();
});

void test("from 50% the compact button shows; each block disables it with its own message", async () => {
  const panel = contextPanel(report({ usedTokens: 150_000, rows: [] }))!;
  let calls = 0;
  const open = await renderPopover({ panel, compact: controls({ onCompact: () => calls++ }) });
  const button = open.q("context-compact") as HTMLButtonElement;
  assert.equal(button.disabled, false);
  await React.act(async () => button.click());
  assert.equal(calls, 1);
  assert.equal(open.q("context-autocompact")?.textContent, "Auto-compacts soon");
  await open.cleanup();

  const messages: Record<string, string | undefined> = {
    turn: undefined,
    answer: "Answer the agent's request first.",
    files: "Send or remove the attached files first.",
  };
  for (const [blocked, text] of Object.entries(messages)) {
    const { q, cleanup } = await renderPopover({ panel, compact: controls({ blocked }) });
    assert.equal((q("context-compact") as HTMLButtonElement).disabled, true, blocked);
    assert.equal(q("context-compact-blocked")?.textContent, text);
    await cleanup();
  }
});

void test("over the window: the overflow line; after a compaction: when it ran", async () => {
  const panel = contextPanel(report({ usedTokens: 210_000, rows: [] }))!;
  const at = new Date(Date.now() - 5 * 60_000).toISOString();
  const { q, cleanup } = await renderPopover({ panel, compact: controls({ lastCompactedAt: at }) });
  assert.equal(q("context-over")?.textContent, "10K over limit");
  assert.equal(q("context-compacted")?.textContent, "Compacted 5 min ago");
  await cleanup();
});

void test("total-only and unknown window: one row, tokens only, no percent", async () => {
  const panel = contextPanel(
    report({ rows: [], contextWindow: null, autoCompactThreshold: null }),
  )!;
  const { q, cleanup } = await renderPopover({ panel });
  assert.equal(q("context-percent"), null);
  assert.equal(q("context-input")?.textContent, "Input50K");
  assert.equal(q("context-row")?.textContent?.includes("Messages and CLI context"), true);
  await cleanup();
});

void test("only the numbers sit in a <bdi>, so the words keep the page's direction", async () => {
  const panel = contextPanel(report({ usedTokens: 210_000, rows: [] }))!;
  const { q, cleanup } = await renderPopover({ panel });
  const bdis = (id: string) =>
    [...(q(id)?.querySelectorAll("bdi") ?? [])].map((b) => b.textContent);
  assert.deepEqual(bdis("context-input"), ["210K"]);
  assert.deepEqual(bdis("context-over"), ["10K"]);
  await cleanup();
  const far = await renderPopover({ panel: contextPanel(report())! });
  assert.deepEqual(
    [...(far.q("context-autocompact")?.querySelectorAll("bdi") ?? [])].map((b) => b.textContent),
    ["120K"],
  );
  assert.equal(far.q("context-autocompact")?.textContent, "120K until auto-compact");
  await far.cleanup();
});

void test("the input bar holds only the used rows; the output bar shows the output count; no tooltips", async () => {
  const { q, cleanup } = await renderPopover({
    panel: contextPanel(report())!,
    breakdown: {
      inputTokens: 49_000,
      cachedInputTokens: 40_000,
      outputTokens: 4_800,
      costUsd: 0.05,
    },
  });
  const segs = (id: string) =>
    [...(q(id)?.nextElementSibling?.querySelectorAll("[data-testid=context-segment]") ?? [])].map(
      (s) => s.getAttribute("data-row"),
    );
  assert.deepEqual(segs("context-input"), ["messages", "builtin_tools", "system_prompt"]);
  assert.deepEqual(segs("context-output"), ["output"]);
  assert.equal(q("context-output")?.textContent, "Output4.8K");
  for (const id of ["context-input", "context-output"]) {
    const line = q(id)!.parentElement!;
    assert.equal(line.children.length, 2, "each line owns its label row and its bar");
    assert.ok(line.classList.contains("flex-col"), "the bar is below the label, at full width");
  }
  const popover = q("context-popover")!;
  assert.equal(popover.querySelector("button[data-state]"), null, "no segment tooltip triggers");
  assert.ok(!popover.textContent?.includes("tokens"), "no token-count text lines");
  await cleanup();
});
