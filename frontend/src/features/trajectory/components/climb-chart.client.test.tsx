/*
 * Mounts the candidate climb in jsdom.
 * climb-chart.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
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
  SVGElement: dom.window.SVGElement,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// The climb reads the pointer type and its own size; jsdom has neither.
const matchMedia = () => ({
  matches: false,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
});
class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(dom.window, { matchMedia, ResizeObserver });
Object.assign(globalThis, { matchMedia, ResizeObserver });
dom.window.HTMLElement.prototype.getBoundingClientRect = () =>
  ({ x: 0, y: 0, left: 0, top: 0, right: 900, bottom: 500, width: 900, height: 500 }) as DOMRect;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { ClimbChart } = await import("./ClimbChart");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { buildClimb, CLIMB_LAYOUT } = await import("../lib/climb");

after(() => dom.window.close());

/** A candidate with no parent: the climb draws it as a bare ring. */
function seed(id: number) {
  return {
    candidate_id: String(id),
    parent_id: null,
    parents_extra: [],
    generation: 0,
    score: 0.5 + id / 10,
    per_example: [],
    prompt: {},
    discovered_at_evals: id,
    iteration: id,
    timestamp: "2026-01-01T00:00:00Z",
  };
}

void test("a node with only a ring has a click area as large as the node, and a click selects it", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picked: string[] = [];
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ClimbChart
          model={buildClimb([seed(0), seed(1), seed(2)], [])}
          live={false}
          selectedId={null}
          newestId={null}
          onSelect={(id: string) => picked.push(id)}
        />
      </TooltipProvider>,
    ),
  );
  const nodes = [...container.querySelectorAll('g[role="button"]')];
  assert.equal(nodes.length, 3, container.innerHTML);
  for (const node of nodes) {
    // A circle with `fill="none"` takes a pointer only on its stroke.
    const filled = [...node.querySelectorAll("circle")].filter(
      (c) => c.getAttribute("fill") !== "none" && Number(c.getAttribute("r")) >= CLIMB_LAYOUT.nodeRadius,
    );
    assert.equal(filled.length, 1, node.outerHTML);
  }
  // Every seed shows the number its drawer shows, and the number never takes the click.
  const numbers = nodes.map((node) => node.querySelector("text[data-node-number]"));
  assert.deepEqual(
    numbers.map((n) => n?.textContent),
    ["1", "2", "3"],
  );
  for (const n of numbers) {
    assert.equal(n!.getAttribute("pointer-events"), "none");
    assert.equal(n!.getAttribute("text-anchor"), "middle");
  }
  await React.act(async () => {
    nodes[1]!.querySelector("[data-node-hit]")!.dispatchEvent(
      new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }),
    );
  });
  assert.deepEqual(picked, ["1"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a climb shrunk to fit gets wider click areas that do not overlap", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const count = 40;
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ClimbChart
          model={buildClimb(
            Array.from({ length: count }, (_, id) => seed(id)),
            [],
          )}
          live={false}
          selectedId={null}
          newestId={null}
          onSelect={() => {}}
        />
      </TooltipProvider>,
    ),
  );
  const areas = [...container.querySelectorAll("[data-node-hit]")];
  assert.equal(areas.length, count);
  for (const area of areas) {
    assert.equal(Number(area.getAttribute("r")), CLIMB_LAYOUT.stepMin / 2);
  }
  await React.act(async () => root.unmount());
  container.remove();
});
