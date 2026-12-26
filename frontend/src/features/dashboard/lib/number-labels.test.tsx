/*
 * Shares, day words, status names and stack tops of the dashboard and its lists.
 * number-labels.render.test.ts spawns this through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { DashboardAnalytics, SidebarJobItem } from "@/shared/lib/api";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  Node: dom.window.Node,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");
dom.window.HTMLElement.prototype.getBoundingClientRect = () =>
  new dom.window.DOMRect(0, 0, 600, 220);
after(() => dom.window.close());

const { createRoot } = await import("react-dom/client");
const { getStatusLabel } = await import("@/shared/constants/job-status");
const { dayLabel } = await import("@/shared/lib/day-label");
const { formatRelativeTime, shareText, signedAmount } = await import("@/shared/lib/formatters");
const { groupJobsByRecency } = await import("@/features/sidebar/lib/group-jobs");
const { StackedTimeline } = await import("../components/AnalyticsCharts");
const { transformChartData } = await import("./transform-chart-data");

const plain = (text: string) => text.replace(/\u200e/g, "");

function analytics(total: number, counts: number[]): DashboardAnalytics {
  const stats = counts.map((count, i) => ({
    name: `m${i}`,
    count,
    success_rate: 1,
    avg_improvement: null,
    avg_runtime_minutes: null,
  }));
  return {
    filtered_total: total,
    status_counts: {},
    optimizer_stats: stats,
    model_stats: stats,
    timeline: [],
    timeline_granularity: "day",
    owner_usage: [],
    access_usage: [],
    improvement_histogram: [],
    runtime_histogram: [],
    top_jobs_by_improvement: [],
  } as unknown as DashboardAnalytics;
}

void test("an optimizer's and a model's share is of all runs, not of the largest count", () => {
  const { optimizerStats, modelStats } = transformChartData(analytics(17, [7, 4, 2, 2, 2]));
  assert.deepEqual(
    optimizerStats.map((row) => Math.round(row.share)),
    [41, 24, 12, 12, 12],
  );
  assert.ok(Math.abs(optimizerStats.reduce((sum, row) => sum + row.share, 0) - 100) < 1e-9);
  assert.equal(Math.round(modelStats[0]!.share), 41);
  assert.equal(transformChartData(analytics(0, [0])).optimizerStats[0]!.share, 0);
});

void test("a share reads 0 or 100 only when it is", () => {
  assert.deepEqual(
    [0, 0.04, 0.99, 1, 41.2, 99, 99.7, 100].map((pct) => plain(shareText(pct))),
    ["0", "<1", "<1", "1", "41", "99", ">99", "100"],
  );
});

void test("a sign stands before the amount, also in right-to-left text", () => {
  // Intl in Hebrew: a right-to-left mark before a gain, a left-to-right mark before a minus.
  assert.equal(signedAmount(2000, "\u200f20.00\u00a0\u200f$"), "\u200e+20.00\u00a0\u200f$");
  assert.equal(
    signedAmount(-190, "\u200f\u200e-1.90\u00a0\u200f$"),
    "\u200f\u200e-1.90\u00a0\u200f$",
  );
  assert.equal(signedAmount(0, "\u200f0.00\u00a0\u200f$"), "\u200f0.00\u00a0\u200f$");
  assert.equal(plain(signedAmount(2000, "$20.00")), "+$20.00");
});

void test("a day reads Today, Yesterday, then its date, across a month and a clock change", () => {
  const now = new Date(2026, 2, 1, 0, 30);
  assert.equal(dayLabel(new Date(2026, 2, 1), now), "Today");
  assert.equal(dayLabel(new Date(2026, 1, 28, 23, 59), now), "Yesterday");
  assert.equal(dayLabel(new Date(2026, 1, 27, 23, 59), now), "Feb 27, 2026");
  const previous = process.env.TZ;
  process.env.TZ = "America/New_York";
  try {
    // November 1, 2026 has 25 hours there.
    assert.equal(dayLabel(new Date(2026, 10, 1), new Date(2026, 10, 2, 9)), "Yesterday");
  } finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
});

void test("the runs list uses the day words of the chat list", () => {
  const job = (id: string, status: string, created_at: Date) =>
    ({ optimization_id: id, status, created_at: created_at.toISOString() }) as SidebarJobItem;
  const now = new Date(2026, 11, 26, 12);
  const groups = groupJobsByRecency(
    [
      job("a", "running", now),
      job("b", "success", new Date(2026, 11, 25, 9)),
      job("c", "failed", new Date(2026, 11, 25, 8)),
      job("d", "success", new Date(2026, 11, 7, 9)),
    ],
    now,
  );
  assert.deepEqual(
    groups.slice(1).map((group) => [group.label, group.jobs.length]),
    [
      ["Yesterday", 2],
      ["Dec 7, 2026", 1],
    ],
  );
});

void test("one day ago is singular", () => {
  const ago = (hours: number) =>
    plain(
      formatRelativeTime(new Date(Date.now() - hours * 3_600_000 - 1000).toISOString()),
    ).replace(/[\u2068\u2069]/g, "");
  assert.equal(ago(23), "23 hr ago");
  assert.equal(ago(24), "1 day ago");
  assert.equal(ago(48), "2 days ago");
});

void test("status names start with a capital", () => {
  assert.deepEqual(["running", "success", "stopped", "unknown_status"].map(getStatusLabel), [
    "Running",
    "Succeeded",
    "Budget reached",
    "unknown_status",
  ]);
});

void test("each stack has a round top, also with only one kind of run", async () => {
  const day = (date: string, success: number, failed: number, other: number) => ({
    date,
    label: date,
    success,
    failed,
    other,
    total: success + failed + other,
  });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <StackedTimeline
        granularity="day"
        data={[day("a", 2, 0, 0), day("b", 0, 1, 0), day("c", 1, 1, 1)]}
      />,
    );
  });
  try {
    const clips = [...container.querySelectorAll('clipPath[id*="bar-stack"] path')];
    assert.equal(clips.length, 3);
    for (const clip of clips) assert.equal(clip.getAttribute("d")!.match(/A/g)?.length, 2);
    assert.deepEqual(
      ["Succeeded", "Failed", "Other"].filter((name) => container.textContent!.includes(name)),
      ["Succeeded", "Failed", "Other"],
    );
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
