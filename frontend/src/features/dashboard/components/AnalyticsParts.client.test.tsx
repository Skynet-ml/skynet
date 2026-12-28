/*
 * Mounts the Analytics range control in jsdom. AnalyticsParts.render.test.ts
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

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { RangeControl } = await import("./AnalyticsParts");
const { useAnalyticsFilters } = await import("../hooks/use-analytics-filters");
const { filterDateLabel } = await import("./AnalyticsFilterChips");
// The tab loads its charts lazily; load them first, so no render meets a half-loaded module.
await import("./AnalyticsCharts");
const { AnalyticsTab } = await import("./AnalyticsTab");
const { transformChartData } = await import("../lib/transform-chart-data");
type TabData = React.ComponentProps<typeof AnalyticsTab>["analyticsData"];
type Filters = ReturnType<typeof useAnalyticsFilters>;

after(() => dom.window.close());

async function click(el: Element) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
  });
}

void test("the presets show inline and a click picks that range", async () => {
  const calls: string[] = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <RangeControl value="30d" onPreset={(next) => calls.push(next)} onCustom={() => {}} />
      </TooltipProvider>,
    );
  });
  try {
    const radios = [...document.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    assert.equal(radios.length, 4);
    assert.equal(radios[1]!.getAttribute("aria-checked"), "true");
    await click(radios[2]!);
    assert.deepEqual(calls, ["90d"]);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a picked day sets a custom range in the filters and a preset clears it", async () => {
  let filters: Filters | null = null;
  function Harness() {
    const f = useAnalyticsFilters();
    filters = f;
    return (
      <RangeControl
        value={f.range}
        from={f.date}
        to={f.dateTo}
        onPreset={f.setRange}
        onCustom={f.setCustomRange}
      />
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <Harness />
      </TooltipProvider>,
    );
  });
  try {
    await React.act(async () => {
      document.querySelector<HTMLButtonElement>('[role="radio"]')!.click();
    });
    assert.equal(filters!.range, "7d");
    const fromPicker = document.querySelector<HTMLButtonElement>('button[aria-label="From"]')!;
    await click(fromPicker);
    const days = [...document.querySelectorAll<HTMLButtonElement>('[role="gridcell"]:not(:disabled)')];
    await click(days[0]!);
    const picked = filters!.date;
    assert.match(picked ?? "", /^\d{4}-\d{2}-\d{2}$/);
    assert.equal(filters!.range, "all");
    assert.ok(filters!.dateTo != null && filters!.dateTo >= picked!);
    assert.equal(filters!.hasFilters, true);

    const radios = [...document.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    assert.ok(radios.every((radio) => radio.getAttribute("aria-checked") !== "true"));
    await click(radios[1]!);
    assert.equal(filters!.range, "30d");
    assert.equal(filters!.date, null);
    assert.equal(filters!.dateTo, null);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("the date chip shows the picked days, also west of UTC", () => {
  const previous = process.env.TZ;
  process.env.TZ = "America/Los_Angeles";
  try {
    assert.equal(filterDateLabel("2026-03-05", "2026-03-10", "en-US"), "Mar 5\u2009–\u200910, 2026");
    assert.equal(filterDateLabel("2026-03-05", null, "en-US"), "Mar 5, 2026");
    assert.equal(filterDateLabel(null, "2026-03-10", "en-US"), "… – Mar 10, 2026");
  } finally {
    process.env.TZ = previous;
  }
});

void test("new filters dim the old charts, but give no empty state of the old filters", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const empty = transformChartData(null);
  const kpis = {
    total: 3,
    successRate: 50,
    runningCount: 0,
    avgImprovement: null,
    bestImprovement: null,
    avgRuntimeSeconds: null,
    totalRows: 0,
  };
  function Tab({ total, stale }: { total: number; stale: boolean }) {
    return (
      <TooltipProvider>
        <AnalyticsTab
          analyticsLoading={stale}
          analyticsStale={stale}
          analyticsError={false}
          analyticsQuery=""
          analyticsData={{ filtered_total: total } as TabData}
          chartData={total ? { ...empty, kpis } : empty}
          filters={useAnalyticsFilters()}
          sessionUser="user"
          onOpenJob={() => {}}
        />
      </TooltipProvider>
    );
  }
  const show = (total: number, stale: boolean) =>
    React.act(async () => root.render(<Tab total={total} stale={stale} />));
  const busy = () => container.querySelectorAll('[aria-busy="true"]').length;
  try {
    await show(3, false);
    assert.equal(busy(), 0);
    const loaded = container.textContent;
    await show(3, true);
    assert.equal(busy(), 1);
    assert.ok(container.querySelector(".opacity-50"), "the old charts are dimmed");
    assert.equal(container.textContent, loaded, "the old numbers stay");
    assert.ok(container.querySelector('[role="radio"]'), "the range control stays");

    await show(0, false);
    const emptyText = container.textContent;
    assert.equal(busy(), 0);
    await show(0, true);
    assert.ok(busy() > 0, "the skeleton stands here");
    assert.notEqual(container.textContent, emptyText);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
