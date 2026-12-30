import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/api") {
      const stub =
        "export const getCorpusFacets = () => new Promise((resolve, reject) => globalThis.facetTest.push({ resolve, reject }));";
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    }
    if (/^@\/shared\/(hooks\/use-wait|lib\/(wait-estimate|layout-hint|page-visible))$/.test(specifier)) {
      const url = new URL(`../../../${specifier.slice(2)}.ts`, import.meta.url).href;
      return { shortCircuit: true, url };
    }
    if (specifier === "../lib/facet-options") return nextResolve(`${specifier}.ts`, context);
    return nextResolve(specifier, context);
  },
});
const { useFacetOptions } = await import("./use-facet-options.ts");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { layoutHint } = await import("@/shared/lib/layout-hint");
const { facetLayoutKey } = await import("../lib/facet-options.ts");
const { createRoot } = await import("react-dom/client");

const FILTERS = {
  models: [] as string[],
  optimizers: [] as string[],
  dateFrom: null as string | null,
  dateTo: null as string | null,
};

test("slow filter values show their progress, and only a good read teaches a time", async (t) => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test/explore" });
  const requests: Array<{ resolve: (data: unknown) => void; reject: (error: Error) => void }> = [];
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    IS_REACT_ACT_ENVIRONMENT: true,
    facetTest: requests,
  });
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  const pass = (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
  let current: ReturnType<typeof useFacetOptions>;
  type ProbeProps = {
    dimension: "models" | "optimizers" | null;
    query?: string;
    limit?: number;
    filters?: typeof FILTERS;
  };
  function Probe({ dimension, query, limit, filters = FILTERS }: ProbeProps) {
    current = useFacetOptions("public", "", filters, dimension, query, limit);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const open = (dimension: "models" | "optimizers" | null) =>
    React.act(async () => root.render(React.createElement(Probe, { dimension })));
  const unknown = expectedWait("explore-facets");
  try {
    await open("models");
    await pass(500);
    assert.equal(current!.wait, null, "a short read shows no line");
    await pass(5500);
    assert.ok(current!.wait);
    await React.act(async () => requests[0]!.reject(new Error("offline")));
    assert.deepEqual([current!.wait, current!.loading], [null, false]);
    assert.equal(expectedWait("explore-facets"), unknown, "a failed read teaches nothing");

    await open("optimizers");
    await pass(6000);
    assert.ok(current!.wait);
    await open(null);
    assert.equal(current!.wait, null);
    assert.equal(expectedWait("explore-facets"), unknown, "a closed picker teaches nothing");

    await open("models");
    await pass(6000);
    await React.act(async () =>
      requests[2]!.resolve({ models: [], optimizers: [], totals: { models: 0, optimizers: 0 } }),
    );
    assert.equal(current!.wait, null);
    assert.notEqual(expectedWait("explore-facets"), unknown);

    // Only the list without a search or a filter is what a new visit opens.
    const answer = async (props: ProbeProps, count: number) => {
      const before = requests.length;
      await React.act(async () => root.render(React.createElement(Probe, props)));
      await pass(1000);
      assert.equal(requests.length, before + 1);
      const models = Array.from({ length: count }, (_, i) => ({ value: `m${i}`, count: 1 }));
      await React.act(async () =>
        requests
          .at(-1)!
          .resolve({ models, optimizers: [], totals: { models: count, optimizers: 0 } }),
      );
    };
    const stored = () => layoutHint(facetLayoutKey("public", "models"));
    await open(null);
    await answer({ dimension: "models", filters: { ...FILTERS } }, 4);
    assert.equal(stored(), 4);
    await answer({ dimension: "models", query: "gpt" }, 1);
    assert.equal(stored(), 4);
    await answer({ dimension: "models", limit: 500 }, 9);
    assert.equal(stored(), 4);
    await answer({ dimension: "models", filters: { ...FILTERS, dateFrom: "2026-01-01" } }, 2);
    assert.equal(stored(), 4);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
});
