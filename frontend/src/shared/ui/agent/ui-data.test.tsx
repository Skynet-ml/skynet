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

import { MAX_SOURCE, parseUiBlock, parseUiSource, type UiElement } from "./ui-block";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { UiActionsContext, UiBlock } = await import("./ui-block-view");
const {
  chartColor,
  chartModel,
  chartPending,
  chartSource,
  MAX_POINTS,
  MAX_SERIES,
  MAX_SLICES,
  UiTooltip,
} = await import("./ui-data");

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
      integerX: false,
      xName: "month",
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

  void it("finds a series with no number in the first row, and skips a text column", () => {
    const model = chartModel(
      chart(
        `<chart type="line" data={[{"x":"a","a":null,"n":"ok"},{"x":"b","a":2,"b":3,"n":"5"}]}/>`,
      ),
    );
    assert.deepEqual(model?.kind === "cartesian" && model.names, ["a", "b"]);
    const blank = chartModel(chart(`<chart title="  " xLabel="" yLabel=" " ${RUNS}/>`));
    assert.deepEqual(blank?.kind === "cartesian" && [blank.title, blank.xLabel, blank.yLabel], [
      undefined,
      undefined,
      undefined,
    ]);
  });

  void it("finds the series of rows that each have their own key in linear time", () => {
    const rows = (n: number) =>
      `<chart data={${JSON.stringify(Array.from({ length: n }, (_, i) => ({ x: i, [`k${i}`]: 1 })))}}/>`;
    assert.equal(chartModel(chart(rows(1000))), null);
    const ratio = growth(rows, 1200, (source) => chartModel(chart(source)));
    assert.ok(ratio < 32, `8x the rows took ${ratio.toFixed(1)}x the time`);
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
      `<chart data={[{"m":"Jan","v":"0x10"}]}/>`,
      `<chart data={[{"m":"Jan","v":"Infinity"}]}/>`,
      `<chart data={[{"m":"a","v":null,"w":1},{"m":"b","v":1,"w":1},{"m":"c","v":"12a","w":1}]}/>`,
      `<chart type="scatter" data={[{"t":"0b1","v":1}]}/>`,
    ])
      assert.equal(chartModel(chart(source)), null, source);
  });

  void it("reads plain decimal numbers and a type in any case", () => {
    const model = chartModel(
      chart(`<chart type="Line" data={[{"t":" -1.5e1 ","v":".5"},{"t":"+2.","v":3}]}/>`),
    );
    assert.equal(model?.kind === "cartesian" && model.type, "line");
    assert.deepEqual(model?.kind === "cartesian" && model.rows, [
      { x: -15, s0: 0.5 },
      { x: 2, s0: 3 },
    ]);
  });

  void it("names the x key for a scatter tooltip", () => {
    const model = chartModel(chart(`<chart type="scatter" data={[{"t":1,"v":2}]}/>`));
    assert.equal(model?.kind === "cartesian" && model.xName, "t");
  });

  void it(`keeps at most ${MAX_SLICES} pie slices, each in its own colour`, () => {
    const rows = Array.from({ length: 20 }, (_, i) => ({ m: `m${i}`, v: i + 1 }));
    const model = chartModel(chart(`<pie-chart data={${JSON.stringify(rows)}}/>`));
    assert.equal(model?.kind === "pie" && model.slices.length, MAX_SLICES);
    assert.equal(model?.total, 20);
    // The largest slices stay, in the order of the data.
    assert.deepEqual(
      model?.kind === "pie" && model.slices.map((slice) => slice.name),
      Array.from({ length: MAX_SLICES }, (_, i) => `m${i + 20 - MAX_SLICES}`),
    );
    const colors = Array.from({ length: MAX_SLICES }, (_, i) => chartColor(i));
    assert.equal(new Set(colors).size, MAX_SLICES);
  });

  void it("keeps the pale chart tokens out of the series a line chart can have", () => {
    const series = Array.from({ length: MAX_SERIES }, (_, i) => chartColor(i));
    assert.equal(series[0], "var(--chart-1)");
    for (const pale of [2, 3, 4, 5]) assert.ok(!series.includes(`var(--chart-${pale})`));
  });

  void it("keeps a positive slice that follows more than the limit of zero slices", () => {
    const rows = [
      ...Array.from({ length: MAX_SLICES }, (_, i) => ({ m: `z${i}`, v: 0 })),
      { m: "big", v: 5 },
    ];
    const model = chartModel(chart(`<pie-chart data={${JSON.stringify(rows)}}/>`));
    assert.equal(model?.kind, "pie");
    if (model?.kind !== "pie") return;
    assert.equal(model.slices.length, MAX_SLICES);
    assert.deepEqual(model.slices.at(-1), { name: "big", value: 5 });
    assert.equal(model.total, MAX_SLICES + 1);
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

  void it("cuts to the first rows of the data before it sorts numeric x values", () => {
    // The x values fall, so the first 250 rows hold x from 299 down to 50.
    const rows = Array.from({ length: 300 }, (_, i) => ({ t: 299 - i, a: 1, b: 2 }));
    const model = chartModel(chart(`<chart type="line" data={${JSON.stringify(rows)}}/>`));
    assert.equal(model?.kind, "cartesian");
    if (model?.kind !== "cartesian") return;
    assert.equal(model.rows.length, 250);
    assert.equal(model.rows[0]!.x, 50);
    assert.equal(model.rows.at(-1)!.x, 299);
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

  void it("reads chart tags in any case", () => {
    assert.equal(chartPending(`<Chart data={[{"m":"Ja`), true);
    assert.equal(chartPending(`<PIE-CHART data={[{"m":"Ja`), true);
  });

  void it("skips a '/>' in a quote and a '<chart' that starts no tag", () => {
    assert.equal(chartPending(`<chart title="a/>b" data={[{"m":"Ja`), true);
    assert.equal(chartPending(`<chart title="<chart" data={[{"m":"Ja`), true);
    assert.equal(chartPending(`<card><text>see <chart</text><text>more`), false);
    assert.equal(chartPending(`<card><chart data={[]}/><text>a <chart</text>`), false);
    assert.equal(chartPending(`<text>{"<chart`), false);
    assert.equal(chartPending(`<text>{"a"}</text><chart data={[{"m":"Ja`), true);
  });

  void it("finds a chart tag that streams past the first parse window", () => {
    const data = JSON.stringify(Array.from({ length: 200 }, (_, i) => ({ m: `m${i}`, v: i })));
    assert.equal(chartPending(`<card><chart data={${data.slice(0, -1)}`), true);
    assert.equal(chartPending(`<card><chart data={${data}}/>`), false);
  });

  void it("reads the tag that the streaming parse holds back, also past 100 diagnostics", () => {
    const errors = "<chart on=1/>".repeat(100);
    const last = (source: string, streaming: boolean) =>
      parseUiSource(source, streaming).diagnostics.at(-1);
    assert.deepEqual(last(`${errors}<card title="a`, true), {
      code: "pending_tag",
      at: errors.length,
    });
    // The complete parse keeps its cap: the unterminated tag past it is not reported.
    assert.equal(parseUiSource(`${errors}<card title="a`).diagnostics.length, 100);
    assert.deepEqual(parseUiSource(`<card>a`, true).diagnostics, []);
  });

  void it("finds a chart tag past 100 diagnostics", () => {
    const errors = "<chart on=1/>".repeat(100);
    assert.equal(chartPending(`${errors}<chart data={[{"m":"Ja`), true);
    assert.equal(chartPending(`${errors}<card title="a`), false);
  });

  void it("counts offsets in the text without the characters that draw nothing", () => {
    const hidden = "\u200b".repeat(6);
    assert.equal(chartPending(`${hidden}<chart<card title="a`), false);
    assert.equal(chartPending(`<text>${hidden}</text><chart data={[{"m":"Ja`), true);
  });

  void it("reads a long run of '<chart' that starts no tag in linear time", () => {
    assert.equal(chartPending("<chart</".repeat(4096)), false);
    const ratio = growth((n) => "<chart</".repeat(n), 4000);
    assert.ok(ratio < 32, `8x the text took ${ratio.toFixed(1)}x the time`);
  });

  void it("reads deeply nested braces in chart tags in linear time", () => {
    const nested = (n: number) => `${"<chart a={".repeat(n)}${"}".repeat(n)}!`;
    assert.equal(chartPending(nested(1000)), false);
    const ratio = growth(nested, 1000);
    assert.ok(ratio < 32, `8x the text took ${ratio.toFixed(1)}x the time`);
  });
});

/**
 * Measure how a reader's time grows when its text grows 8 times.
 *
 * A wall-clock bound fails on a loaded machine; a ratio of two times on the same machine does
 * not. A linear scan gives about 8, a quadratic one about 64, so a bound of 32 leaves 4x room
 * for noise. Each round times both texts back to back and repeats the call until the small
 * text takes about 10 ms. Load only adds time, so the fastest of seven rounds for each text
 * is the closest to its true time.
 *
 * Args:
 *   make: Build the text for a size.
 *   n: The small size. The large text, 8n, must stay under MAX_SOURCE.
 *   read: The reader to time.
 *
 * Returns:
 *   The fastest time for 8n divided by the fastest time for n.
 */
function growth(
  make: (n: number) => string,
  n: number,
  read: (source: string) => unknown = chartPending,
): number {
  const small = make(n);
  const large = make(8 * n);
  assert.ok(large.length < MAX_SOURCE, "the parser cuts the large text");
  const time = (source: string, calls: number) => {
    const start = performance.now();
    for (let i = 0; i < calls; i++) read(source);
    return performance.now() - start;
  };
  time(large, 1);
  const calls = Math.max(1, Math.ceil(10 / Math.max(time(small, 1), 0.01)));
  let best = { small: Infinity, large: Infinity };
  for (let round = 0; round < 7; round++) {
    best = {
      small: Math.min(best.small, time(small, calls)),
      large: Math.min(best.large, time(large, calls)),
    };
  }
  return best.large / Math.max(best.small, 0.01);
}

void describe("UiChart", () => {
  void it("draws a valid chart as a labelled image with a legend per series", () => {
    const html = render(`<chart type="bar" title="Runs" ${RUNS} x="month"/>`);
    // Only the plot is an image, so the legend names stay in the a11y tree.
    assert.doesNotMatch(html, /<figure[^>]*role=/);
    assert.match(html, /<div dir="ltr" style="height:240px" role="img" aria-label="Runs"/);
    assert.match(
      html,
      /role="img"[^>]*><div class="recharts-responsive-container[^]*?<\/div><\/div><ul class="[^"]*"><li/,
    );
    assert.match(html, /recharts-responsive-container/);
    assert.match(html, /<li[^>]*>.*runs.*<li[^>]*>.*wins/);
    // A chart holds no controls: the legend is static.
    assert.doesNotMatch(html, /<button|aria-pressed/);
    assert.match(html, /var\(--chart-1\)/);
  });

  void it("names an untitled chart and draws a pie chart", () => {
    const html = render(`<pie-chart data={[{"m":"A","v":3},{"m":"B","v":1}]}/>`);
    assert.match(html, /aria-label="Chart"/);
    assert.match(html, /<li[^>]*>.*>A<.*<li[^>]*>.*>B</);
    assert.match(render(`<chart title="" ${RUNS}/>`), /aria-label="Chart"/);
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
    // Two series draw two points per row.
    const pairs = Array.from({ length: 300 }, (_, i) => ({ i, a: i, b: i }));
    assert.match(
      render(`<chart type="line" data={${JSON.stringify(pairs)}}/>`),
      /Shows the first 500 of 600 points\./,
    );
    const slices = Array.from({ length: 20 }, (_, i) => ({ m: `m${i}`, v: 1 }));
    const pie = render(`<pie-chart data={${JSON.stringify(slices)}}/>`);
    assert.match(pie, /Shows the 12 largest of 20 slices\./);
    assert.equal(pie.match(/<li/g)?.length, 12);
    // Each kept slice takes its own design-system chart token.
    for (let i = 1; i <= 12; i++) assert.match(pie, new RegExp(`var\\(--chart-${i}\\)`));
  });

  void it("takes the full width in a column and a share of a row", () => {
    // recharts draws a percent-wide plot at 0 px in a box that has no width of its own.
    const figure = (html: string) => /<figure class="([^"]*)"/.exec(html)?.[1]?.split(" ") ?? [];
    const pie = `<pie-chart data={[{"m":"A","v":3}]}/>`;
    for (const html of [
      render(`<row><chart ${RUNS}/>${pie}</row>`),
      render(`<col align="center">${pie}</col>`),
    ]) {
      const classes = figure(html);
      for (const name of ["w-full", "flex-1", "min-w-60"]) assert.ok(classes.includes(name), name);
    }
  });

  void it("shows an x value of 0 as the tooltip title", () => {
    const html = renderToStaticMarkup(
      <UiTooltip active label={0} payload={[{ value: 3, name: "runs" }]} />,
    );
    assert.match(html, /<p class="[^"]*">0<\/p>/);
  });

  void it("shows a placeholder while the chart streams, and draws it once complete", () => {
    assert.match(render(`<chart data={[{"m":"Jan","v":`, true), /Drawing the chart/);
    assert.equal(
      render(`<chart data={[{"m":"Jan","v":`, true).match(/Drawing the chart/g)?.length,
      1,
    );
    assert.match(
      render(`<chart data={[{"m":"a","v":1}]}/>`, true),
      /recharts-responsive-container/,
    );
  });

  void it("ends a chart tag without '/>', so the elements after it still draw", () => {
    for (const open of [false, true]) {
      const html = render(`<chart data={[{"m":"a","v":1}]}><text>after</text></chart>`, open);
      assert.match(html, /recharts-responsive-container/);
      assert.match(html, />after</);
      assert.doesNotMatch(html, /Drawing the chart/);
    }
    const html = render(`<pie-chart data={[{"m":"a","v":1}]}><badge>B</badge>`);
    assert.match(html, />B</);
  });

  void it("writes the fallback markup back from the props", () => {
    assert.equal(
      chartSource(chart(`<chart type="x" title="T" data={[1]}/>`)),
      `<chart type="x" title="T" data={[1]}/>`,
    );
  });
});

// Draws a block in jsdom, reads the result, then unmounts. The read runs before the unmount,
// as a failed assert before it leaves the chart's timers alive and hangs.
async function drawInBrowser<T>(
  source: string,
  read: (container: HTMLElement) => T,
  setup?: (window: Window) => void,
): Promise<T> {
  const { JSDOM } = await import("jsdom");
  const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
  setup?.(dom.window as unknown as Window);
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
        <UiBlock source={source} open={false} />
      </UiActionsContext.Provider>,
    ),
  );
  const result = read(container as unknown as HTMLElement);
  await React.act(async () => root.unmount());
  dom.window.close();
  return result;
}

// Recharts draws the tick labels in a layer of their own, outside the axis group.
const xTicks = (container: HTMLElement) =>
  Array.from(
    container.querySelectorAll('.recharts-cartesian-axis-tick-value[orientation="bottom"]'),
  ).map((tick) => tick.textContent);

void describe("UiChart in a browser", () => {
  void it("draws every series as SVG, with no control in the chart", async () => {
    const { lines, hasSvg, focusable, controls } = await drawInBrowser(
      `<chart type="line" ${RUNS} x="month"/>`,
      (container) => {
        // The plot is one image: nothing inside it takes the keyboard focus.
        const plot = container.querySelector('[role="img"]')!;
        return {
          lines: container.querySelectorAll(".recharts-line").length,
          hasSvg: plot.querySelector("svg") !== null,
          focusable:
            plot.querySelector('[tabindex]:not([tabindex="-1"]), [role="application"]')
              ?.outerHTML ?? null,
          controls: container.querySelectorAll("button, input, select, textarea").length,
        };
      },
    );
    assert.equal(lines, 2);
    assert.ok(hasSvg);
    assert.equal(focusable, null);
    assert.equal(controls, 0);
  });

  void it("puts no focus stop in any kind of chart", async () => {
    for (const source of [
      `<chart type="bar" ${RUNS}/>`,
      `<chart type="area" ${RUNS}/>`,
      `<chart type="scatter" data={[{"t":1,"v":2},{"t":2,"v":3}]}/>`,
      `<pie-chart data={[{"m":"A","v":3},{"m":"B","v":2}]}/>`,
    ]) {
      const { hasSvg, focusable } = await drawInBrowser(source, (container) => {
        const plot = container.querySelector('[role="img"]')!;
        return {
          hasSvg: plot.querySelector("svg path") !== null,
          focusable:
            plot.querySelector('[tabindex]:not([tabindex="-1"]), [role="application"]')
              ?.outerHTML ?? null,
        };
      });
      assert.ok(hasSvg, source);
      assert.equal(focusable, null, source);
    }
  });

  void it("draws whole-number x ticks for whole-number x values, and keeps decimals", async () => {
    const years = await drawInBrowser(
      `<chart type="line" data={[{"year":2021,"v":1},{"year":2022,"v":2},{"year":2023,"v":3}]} x="year"/>`,
      xTicks,
    );
    assert.ok(years.length > 0);
    assert.deepEqual(
      years.filter((tick) => !/^\d+$/.test(tick ?? "")),
      [],
    );
    const fractions = await drawInBrowser(
      `<chart type="line" data={[{"t":0.5,"v":1},{"t":1.5,"v":2}]} x="t"/>`,
      xTicks,
    );
    assert.ok(fractions.some((tick) => tick?.includes(".")));
  });

  void it("widens the y axis to fit long tick values", async () => {
    // jsdom does no layout, so each tick value measures 7 px per character, as at 11 px.
    const measureTicks = (window: Window) => {
      const element = (window as unknown as { Element: typeof Element }).Element;
      const original = element.prototype.getBoundingClientRect;
      element.prototype.getBoundingClientRect = function (this: Element) {
        if (!this.classList.contains("recharts-cartesian-axis-tick-value")) {
          return original.call(this);
        }
        const width = (this.textContent ?? "").length * 7;
        return {
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          bottom: 11,
          right: width,
          width,
          height: 11,
        } as DOMRect;
      };
    };
    const { plotLeft, widest } = await drawInBrowser(
      `<chart data={[{"m":"a","v":1250000},{"m":"b","v":2400000}]}/>`,
      (container) => ({
        plotLeft: Number(
          container.querySelector(".recharts-cartesian-grid-horizontal line")?.getAttribute("x1"),
        ),
        widest: Math.max(
          ...Array.from(
            container.querySelectorAll('.recharts-cartesian-axis-tick-value[orientation="left"]'),
          ).map((tick) => (tick.textContent ?? "").length * 7),
        ),
      }),
      measureTicks,
    );
    assert.ok(widest >= 49, `widest tick ${widest}`);
    assert.ok(plotLeft >= widest, `plot starts at ${plotLeft}, widest tick is ${widest}`);
  });
});
