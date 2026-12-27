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
  CustomEvent: dom.window.CustomEvent,
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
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

/**
 * Mount a live climb with ``count`` versions; ``grow`` renders it with more, and
 * with ``live`` false the run has ended. ``scores`` replaces the rising scores.
 */
async function mountLive(count: number, scores: Record<number, number> = {}, startsLive = true) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const grow = (n: number, live = true) =>
    React.act(async () =>
      root.render(
        <TooltipProvider>
          <ClimbChart
            model={buildClimb(
              Array.from({ length: n }, (_, i) => ({ ...seed(i), score: scores[i] ?? seed(i).score })),
              [],
            )}
            live={live}
            selectedId={null}
            newestId={null}
            scoreDecimals={2}
            onSelect={() => {}}
          />
        </TooltipProvider>,
      ),
    );
  await grow(count, startsLive);
  const canvas = () =>
    document.querySelector<HTMLElement>("[data-trajectory-controls]")!.parentElement!;
  const tx = () =>
    Number(/translate\(([-\d.]+)/.exec(canvas().querySelector("svg > g")!.getAttribute("transform")!)![1]);
  const pointer = (type: string, clientX: number, buttons = 1) =>
    React.act(async () => {
      canvas().dispatchEvent(
        new dom.window.MouseEvent(type, { bubbles: true, clientX, clientY: 300, button: 0, buttons }),
      );
    });
  const close = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { canvas, grow, tx, pointer, close };
}

void test("a drag starts from the present view when a version arrives after the press", async () => {
  const climb = await mountLive(12);
  await climb.pointer("pointerdown", 100);
  await climb.grow(13);
  const before = climb.tx();
  await climb.pointer("pointermove", 106);
  assert.equal(climb.tx() - before, 6);
  await climb.close();
});

void test("a drag that moves nothing keeps the climb following new versions", async () => {
  const start = await untouched(15);
  const climb = await mountLive(3);
  await climb.pointer("pointerdown", 100);
  await climb.pointer("pointermove", 160);
  assert.equal(climb.tx(), 0);
  await climb.pointer("pointerup", 160, 0);
  await climb.grow(15);
  assert.equal(transformOf(climb.canvas()), start);
  // A drag that moves the climb still stops it.
  await climb.pointer("pointerdown", 100);
  await climb.pointer("pointermove", 160);
  await climb.pointer("pointerup", 160, 0);
  const moved = climb.tx();
  await climb.grow(16);
  assert.equal(climb.tx(), moved);
  await climb.close();
});

void test("a move with no button down does not pan after a release that went elsewhere", async () => {
  const climb = await mountLive(12);
  const before = climb.tx();
  await climb.pointer("pointerdown", 100);
  await climb.pointer("pointermove", 180, 0);
  await climb.pointer("pointermove", 190, 1);
  assert.equal(climb.tx(), before);
  await climb.close();
});

void test("a version grows from the center of its ring, also after the ring moved", async () => {
  const climb = await mountLive(3);
  const centers = () =>
    [...climb.canvas().querySelectorAll('svg g[role="button"]')].map((node) => {
      const hit = node.querySelector("[data-node-hit]")!;
      return {
        ring: `${hit.getAttribute("cx")}px ${hit.getAttribute("cy")}px`,
        origin: (node as SVGElement).style.transformOrigin.split(" ").slice(0, 2).join(" "),
      };
    });
  const before = centers();
  await climb.grow(12);
  const now = centers();
  assert.notEqual(now[1]!.ring, before[1]!.ring);
  for (const { ring, origin } of now) assert.equal(origin, ring);
  await climb.close();
});

void test("a climb that starts panned shows no cut axis label", async () => {
  const climb = await mountLive(12);
  assert.ok(climb.tx() < 0);
  assert.equal(climb.canvas().querySelectorAll("svg g[aria-hidden] text").length, 0);
  await climb.close();
  const short = await mountLive(3);
  assert.equal(short.tx(), 0);
  // Five tick labels and the names of the two axes.
  assert.equal(short.canvas().querySelectorAll("svg g[aria-hidden] text").length, 7);
  await short.close();
});

/** Move the keyboard focus to version ``index``, as Tab or a closed drawer does. */
async function focusVersion(canvas: HTMLElement, index: number) {
  const node = canvas.querySelectorAll<SVGElement>('svg g[role="button"]')[index]!;
  await React.act(async () => node.focus());
  assert.ok(node.matches(":focus-visible"));
}

const transformOf = (canvas: HTMLElement) =>
  canvas.querySelector("svg > g")!.getAttribute("transform")!;

/** Where a climb with ``count`` versions starts when nobody touched it. */
async function untouched(count: number, zoomedOut = false) {
  const climb = await mountLive(count);
  if (zoomedOut) await zoomOut(climb.canvas());
  const transform = transformOf(climb.canvas());
  await climb.close();
  return transform;
}

async function zoomOut(canvas: HTMLElement) {
  const button = canvas.querySelectorAll<HTMLButtonElement>("[data-trajectory-controls] button")[1]!;
  for (let i = 0; i < 20 && !button.disabled; i++) await React.act(async () => button.click());
  assert.ok(button.disabled);
}

void test("focus on a version in view does not stop the climb from following new versions", async () => {
  const start = await untouched(15);
  const climb = await mountLive(12);
  const before = climb.tx();
  await focusVersion(climb.canvas(), 11);
  assert.equal(climb.tx(), before);
  await climb.grow(15);
  assert.equal(transformOf(climb.canvas()), start);
  await climb.close();
});

void test("focus on a version whose ring is whole does not move the climb, also without room around it", async (t) => {
  // At this size version 3 is 46px from the left edge and score 0 is 42px above the legend.
  const box = dom.window.HTMLElement.prototype;
  for (const [side, px] of [
    ["clientWidth", 890],
    ["clientHeight", 466],
  ] as const) {
    Object.defineProperty(box, side, { configurable: true, get: () => px });
    t.after(() => Reflect.deleteProperty(box, side));
  }
  for (const [index, scores] of [
    [2, {}],
    [8, Object.fromEntries(Array.from({ length: 13 }, (_, i) => [i, i === 8 ? 0 : 0.5 + i / 100]))],
  ] as const) {
    const climb = await mountLive(12, scores);
    const before = transformOf(climb.canvas());
    await focusVersion(climb.canvas(), index);
    assert.equal(transformOf(climb.canvas()), before);
    const start = climb.tx();
    await climb.grow(13);
    assert.equal(climb.tx(), start - CLIMB_LAYOUT.stepMin);
    await climb.close();
  }
});

const resetButton = (canvas: HTMLElement) =>
  canvas.querySelectorAll<HTMLButtonElement>("[data-trajectory-controls] button")[2]!;

void test("a run that ends keeps the view, and only reset goes to the best version", async () => {
  const best = { 1: 9 };
  const climb = await mountLive(15, best);
  const watched = climb.tx();
  await climb.grow(15, false);
  assert.equal(climb.tx(), watched);
  await React.act(async () => resetButton(climb.canvas()).click());
  const reset = climb.tx();
  assert.ok(reset > watched);
  await climb.close();
  // A finished run that is opened starts where reset goes.
  const opened = await mountLive(15, best, false);
  assert.equal(opened.tx(), reset);
  await opened.close();
});

void test("a last version that arrives with the end of the run comes into view", async () => {
  const best = { 1: 9 };
  const climb = await mountLive(12, best);
  await climb.grow(15);
  const newest = climb.tx();
  await climb.close();
  const ended = await mountLive(12, best);
  await ended.grow(15, false);
  assert.equal(ended.tx(), newest);
  await ended.close();
});

void test("the end of the run keeps a full view full and a moved view where it is", async () => {
  const full = await mountLive(15, { 1: 9 });
  await zoomOut(full.canvas());
  const before = transformOf(full.canvas());
  await full.grow(15, false);
  assert.equal(transformOf(full.canvas()), before);
  await full.close();
  const moved = await mountLive(15, { 7: 9 });
  const start = moved.tx();
  await focusVersion(moved.canvas(), 2);
  const there = moved.tx();
  assert.ok(there > start);
  await moved.grow(16, false);
  assert.equal(moved.tx(), there);
  await moved.close();
});

void test("focus keeps the full view full when new versions arrive", async () => {
  const full = await untouched(15, true);
  const climb = await mountLive(12);
  await zoomOut(climb.canvas());
  const before = transformOf(climb.canvas());
  await focusVersion(climb.canvas(), 11);
  assert.equal(transformOf(climb.canvas()), before);
  await climb.grow(15);
  assert.notEqual(full, before);
  assert.equal(transformOf(climb.canvas()), full);
  await climb.close();
});

void test("focus on a version out of view moves there, and new versions do not move it away", async () => {
  const climb = await mountLive(15);
  const start = climb.tx();
  await focusVersion(climb.canvas(), 0);
  const moved = climb.tx();
  assert.ok(moved > start);
  await climb.grow(16);
  assert.equal(climb.tx(), moved);
  await climb.close();
});

void test("Escape leaves fullscreen only when no drawer is open", async () => {
  const climb = await mountLive(3);
  const fullscreen = () => climb.canvas().classList.contains("fixed");
  const escape = () =>
    React.act(async () => {
      document.body.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
  const toggle = () =>
    [...climb.canvas().querySelectorAll<HTMLButtonElement>("[data-trajectory-controls] button")].at(-1)!;
  await React.act(async () => {
    toggle().focus();
    toggle().click();
  });
  assert.ok(fullscreen());
  assert.ok(document.activeElement === toggle(), "the canvas moved in the page and kept the focus");
  const drawer = document.createElement("div");
  drawer.setAttribute("role", "dialog");
  drawer.dataset.state = "open";
  document.body.append(drawer);
  await escape();
  assert.ok(fullscreen());
  drawer.remove();
  await escape();
  assert.ok(!fullscreen());
  assert.ok(document.activeElement === toggle());
  await climb.close();
});

void test("the agent run viewer returns the focus to the button that opened it", async () => {
  const { AgentRunViewer } = await import("./AgentRunViewer");
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  function Page() {
    const [open, setOpen] = React.useState(false);
    return (
      <>
        <button onClick={() => setOpen(true)} />
        <AgentRunViewer optimizationId="o1" run={null} open={open} onOpenChange={setOpen} />
      </>
    );
  }
  await React.act(async () => root.render(<Page />));
  const opener = host.querySelector("button")!;
  await React.act(async () => {
    opener.focus();
    opener.click();
  });
  const viewer = document.querySelector('[role="dialog"]');
  assert.ok(viewer?.contains(document.activeElement));
  await React.act(async () => {
    document.activeElement!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
  });
  // Radix gives the focus back in a timer.
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.ok(document.activeElement === opener);
  await React.act(async () => root.unmount());
  host.remove();
});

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
          scoreDecimals={2}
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
  // Sibling scores show the same number of decimals.
  assert.deepEqual(
    nodes.map((node) => node.querySelector("text[data-node-score]")?.textContent),
    ["0.50", "0.60", "0.70"],
  );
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
