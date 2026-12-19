/*
 * Chart models and server renders. ui-block-view.render.test.ts spawns it through jiti
 * inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";

import { parseUiBlock, type UiElement } from "./ui-block";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { UiActionsContext, UiBlock } = await import("./ui-block-view");
const { chartModel, chartPending, chartSource, MAX_POINTS } = await import("./ui-data");

setServerMessages(buildActiveCatalog("en"), "en");
setClientLocale("en");

const chart = (source: string, streaming = false) =>
  parseUiBlock(source, streaming)[0] as UiElement;

const render = (source: string, open = false) =>
  renderToStaticMarkup(
    <UiActionsContext.Provider value={{ send: () => {}, busy: false }}>
      <UiBlock source={source} open={open} />
    </UiActionsContext.Provider>,
  );

const RUNS = `data={[{"month":"Jan","runs":4,"wins":1},{"month":"Feb","runs":"6","wins":3}]}`;

void describe("chartModel", () => {
  void it("reads rows, the x key and the series from literal props", () => {
    const model = chartModel(chart(`<chart type="line" ${RUNS} x="month" series={["runs"]}/>`));
    assert.deepEqual(model, {
      kind: "cartesian",
      type: "line",
      title: undefined,
      xLabel: undefined,
      yLabel: undefined,
      numericX: false,
      names: ["runs"],
      rows: [
        { x: "Jan", s0: 4 },
        { x: "Feb", s0: 6 },
      ],
      total: 2,
    });
  });

  void it("defaults to a bar chart, the first key as x and each numeric key as a series", () => {
    const model = chartModel(chart(`<chart ${RUNS}/>`));
    assert.equal(model?.kind, "cartesian");
    if (model?.kind !== "cartesian") return;
    assert.equal(model.type, "bar");
    assert.deepEqual(model.names, ["runs", "wins"]);
  });

  void it("sorts numeric x values for a line and keeps a gap for a missing value", () => {
    const model = chartModel(
      chart(
        `<chart type="line" data={[{"t":3,"v":1},{"t":1,"v":null},{"t":2}]} x="t" series={["v"]}/>`,
      ),
    );
    assert.equal(model?.kind === "cartesian" && model.numericX, true);
    assert.deepEqual(model?.kind === "cartesian" && model.rows, [
      { x: 1, s0: null },
      { x: 2, s0: null },
      { x: 3, s0: 1 },
    ]);
  });

  void it("rejects an unknown type, bad numbers, bad data and too many series", () => {
    for (const source of [
      `<chart type="radar" ${RUNS}/>`,
      `<chart data={[{"m":"Jan","v":"many"}]}/>`,
      `<chart data={[{"m":"Jan","v":4}]} series={["v", 3]}/>`,
      `<chart data={[]}/>`,
      `<chart data={[1, 2]}/>`,
      `<chart data="1,2"/>`,
      `<chart data={[{"m":{"a":1},"v":4}]}/>`,
      `<chart type="scatter" ${RUNS}/>`,
      `<chart data={[{"x":1,"a":1,"b":1,"c":1,"d":1,"e":1,"f":1,"g":1}]}/>`,
      `<chart data={[{"m":"Jan"}]} x="m"/>`,
    ])
      assert.equal(chartModel(chart(source)), null, source);
  });

  void it("rejects a series that names no key of any row, prototype names included", () => {
    for (const key of ["constructor", "__proto__", "runz"])
      assert.equal(chartModel(chart(`<chart ${RUNS} series={["runs", "${key}"]}/>`)), null, key);
  });

  void it(`draws at most ${MAX_POINTS} points and keeps the total`, () => {
    const rows = Array.from({ length: 300 }, (_, i) => ({ i, a: i, b: i * 2 }));
    const model = chartModel(chart(`<chart type="line" data={${JSON.stringify(rows)}}/>`));
    assert.equal(model?.kind === "cartesian" && model.rows.length, 250);
    assert.equal(model?.total, 300);
  });

  void it("reads a pie chart and rejects negative or all-zero slices", () => {
    const model = chartModel(
      chart(`<pie-chart title="Spend" data={[{"model":"A","usd":3},{"model":"B","usd":1}]}/>`),
    );
    assert.deepEqual(model, {
      kind: "pie",
      title: "Spend",
      slices: [
        { name: "A", value: 3 },
        { name: "B", value: 1 },
      ],
      total: 2,
    });
    assert.equal(chartModel(chart(`<pie-chart data={[{"m":"A","v":-1}]}/>`)), null);
    assert.equal(chartModel(chart(`<pie-chart data={[{"m":"A","v":0}]}/>`)), null);
  });
});

void describe("chartPending", () => {
  void it("is true only inside a chart tag that has not ended", () => {
    assert.equal(chartPending(`<card><chart data={[{"m":"Ja`), true);
    assert.equal(chartPending(`<card><chart data={[]}/>`), false);
    assert.equal(chartPending(`<chart data={[]}></chart>`), false);
    assert.equal(chartPending(`<card><text>a</text>`), false);
  });
});

void describe("UiChart", () => {
  void it("draws a valid chart as a labelled image with a legend per series", () => {
    const html = render(`<chart type="bar" title="Runs" ${RUNS} x="month"/>`);
    assert.match(html, /<figure role="img" aria-label="Runs"/);
    assert.match(html, /recharts-responsive-container/);
    assert.match(html, /aria-pressed="true"[^>]*>.*runs.*aria-pressed="true"[^>]*>.*wins/);
    assert.match(html, /var\(--ui-chart-1\)/);
  });

  void it("names an untitled chart and draws a pie chart", () => {
    const html = render(`<pie-chart data={[{"m":"A","v":3},{"m":"B","v":1}]}/>`);
    assert.match(html, /aria-label="Chart"/);
    assert.match(html, /aria-pressed="true"[^>]*>.*>A<.*aria-pressed="true"[^>]*>.*>B</);
  });

  void it("keeps the axes left to right in a right-to-left block", () => {
    // The lint bars Hebrew literals in source, so the RTL title comes from code points.
    const title = String.fromCodePoint(0x5e8, 0x5d9, 0x5e6, 0x5d5, 0x5ea);
    const html = render(`<card><title>${title}</title><chart ${RUNS}/></card>`);
    assert.match(html, /^<div dir="rtl"/);
    assert.match(html, /<div dir="ltr" style="height:240px"/);
  });

  void it("shows the markup as code when the chart is not valid", () => {
    const html = render(`<chart type="radar" data={[{"m":"a","v":1}]}/>`);
    assert.doesNotMatch(html, /recharts-responsive-container/);
    assert.match(html, /<pre[^>]*>&lt;chart type=&quot;radar&quot; data=\{\[\{&quot;m&quot;/);
  });

  void it("notes the cut when the data passes the point limit", () => {
    const rows = Array.from({ length: 600 }, (_, i) => ({ i, v: i }));
    const html = render(`<chart type="line" data={${JSON.stringify(rows)}}/>`);
    assert.match(html, /Shows the first 500 of 600 points\./);
  });

  void it("shows a placeholder while the chart streams, and draws it once complete", () => {
    assert.match(render(`<chart data={[{"m":"Jan","v":`, true), /Drawing the chart/);
    assert.match(render(`<chart data={[{"m":"a","v":1}]}>`, true), /Drawing the chart/);
    assert.equal(
      render(`<chart data={[{"m":"Jan","v":`, true).match(/Drawing the chart/g)?.length,
      1,
    );
    assert.match(
      render(`<chart data={[{"m":"a","v":1}]}/>`, true),
      /recharts-responsive-container/,
    );
  });

  void it("writes the fallback markup back from the props", () => {
    assert.equal(
      chartSource(chart(`<chart type="x" title="T" data={[1]}/>`)),
      `<chart type="x" title="T" data={[1]}/>`,
    );
  });
});

void describe("UiChart in a browser", () => {
  void it("draws the series as SVG, and a legend click hides one and shows it again", async () => {
    const { JSDOM } = await import("jsdom");
    const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
    // A sized box: jsdom does no layout, and the chart draws nothing at size 0.
    class FixedResizeObserver {
      constructor(private readonly callback: ResizeObserverCallback) {}
      observe(target: Element) {
        this.callback(
          [{ target, contentRect: { width: 600, height: 240 } } as unknown as ResizeObserverEntry],
          this as unknown as ResizeObserver,
        );
      }
      unobserve() {}
      disconnect() {}
    }
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      HTMLElement: dom.window.HTMLElement,
      Element: dom.window.Element,
      Node: dom.window.Node,
      ResizeObserver: FixedResizeObserver,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const { createRoot } = await import("react-dom/client");
    const container = dom.window.document.createElement("div");
    dom.window.document.body.append(container);
    const root = createRoot(container);
    await React.act(async () =>
      root.render(
        <UiActionsContext.Provider value={{ send: () => {}, busy: false }}>
          <UiBlock source={`<chart type="line" ${RUNS} x="month"/>`} open={false} />
        </UiActionsContext.Provider>,
      ),
    );
    assert.equal(container.querySelectorAll(".recharts-line").length, 2);
    const runs = container.querySelector("button")!;
    await React.act(async () =>
      runs.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true })),
    );
    assert.equal(runs.getAttribute("aria-pressed"), "false");
    assert.equal(container.querySelectorAll(".recharts-line").length, 1);
    await React.act(async () =>
      runs.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true })),
    );
    assert.equal(container.querySelectorAll(".recharts-line").length, 2);
    await React.act(async () => root.unmount());
    dom.window.close();
  });
});
