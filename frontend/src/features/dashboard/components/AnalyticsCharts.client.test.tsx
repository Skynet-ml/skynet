/*
 * Clicks and reads the dashboard charts in jsdom. AnalyticsCharts.render.test.ts
 * spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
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
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

// Recharts draws nothing in a box without a size.
for (const [side, px] of [
  ["offsetWidth", 600],
  ["offsetHeight", 240],
] as const) {
  Object.defineProperty(dom.window.HTMLElement.prototype, side, { get: () => px });
}
dom.window.HTMLElement.prototype.getBoundingClientRect = () =>
  ({ x: 0, y: 0, top: 0, left: 0, right: 600, bottom: 240, width: 600, height: 240 }) as DOMRect;

const { createRoot } = await import("react-dom/client");
const { RangeHistogram, StackedTimeline } = await import("./AnalyticsCharts");

after(() => dom.window.close());

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  // The size and the bars come in later frames.
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 500)));
  return {
    container,
    close: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

async function clickBar(container: Element, index: number) {
  const bar = container.querySelectorAll(".recharts-bar-rectangle")[index];
  assert.ok(bar, container.innerHTML.slice(0, 2000));
  await React.act(async () => {
    (bar.querySelector("path") ?? bar).dispatchEvent(
      new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }),
    );
  });
}

const day = (date: string, success: number) => ({
  date,
  label: date.slice(5),
  success,
  failed: 0,
  other: 0,
  total: success,
});

void test("a click on a timeline bar picks its own day, also after empty days", async () => {
  const picked: string[] = [];
  const chart = await mount(
    <StackedTimeline
      data={[day("2026-12-01", 0), day("2026-12-02", 0), day("2026-12-03", 2), day("2026-12-26", 5)]}
      granularity="day"
      onSelect={(start, end) => picked.push(`${start}..${end}`)}
    />,
  );
  await clickBar(chart.container, 0);
  await clickBar(chart.container, 1);
  assert.deepEqual(picked, ["2026-12-03..2026-12-03", "2026-12-26..2026-12-26"]);
  await chart.close();
});

void test("a click on a histogram bar picks its own bucket, also after empty ones", async () => {
  const data = [0, 0, 4].map((count, i) => ({ label: `${i}`, count, min: i, max: i + 1 }));
  const picked: string[] = [];
  const chart = await mount(
    <RangeHistogram
      data={data as never}
      unitLabel="%"
      onBucketClick={(bar) => picked.push(bar.label)}
    />,
  );
  await clickBar(chart.container, 0);
  assert.deepEqual(picked, ["2"]);
  await chart.close();
});

void test("a count axis shortens numbers from 100,000", async () => {
  const ticks = async (total: number) => {
    const chart = await mount(<StackedTimeline data={[day("2026-12-26", total)]} granularity="day" />);
    const texts = [...chart.container.querySelectorAll(".recharts-yAxis-tick-labels text")].map(
      (el) => el.textContent,
    );
    await chart.close();
    return texts;
  };
  const large = await ticks(400_000);
  assert.ok(large.includes("400K"), large.join());
  const small = await ticks(4_000);
  assert.ok(small.includes("4000"), small.join());
});
