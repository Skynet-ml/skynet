/*
 * Mounts the candidate tree in jsdom.
 * trajectory-tree.render.test.ts runs this file through jiti inside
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
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// The tree reads its own size; jsdom has neither.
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
for (const [name, value] of [["clientWidth", 900], ["clientHeight", 560]] as const) {
  Object.defineProperty(dom.window.HTMLElement.prototype, name, { get: () => value });
}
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
const { TrajectoryTree } = await import("./TrajectoryTree");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { runScoreDecimals } = await import("@/shared/lib/blackbox-scores");
const { layoutTrajectory } = await import("../lib/layout");

after(() => dom.window.close());

/** A candidate `id` that branched from `parent`. */
function candidate(id: number, parent: number | null, score: number) {
  return {
    candidate_id: String(id),
    parent_id: parent === null ? null : String(parent),
    parents_extra: [],
    generation: id,
    score,
    per_example: [],
    prompt: {},
    discovered_at_evals: id,
    iteration: id,
    timestamp: "2026-01-01T00:00:00Z",
  };
}

const REJECTED = {
  rejection_id: "r1",
  iteration: 9,
  parent_id: "0",
  parent_score: 0.01,
  proposal_score: 0.539,
  subsample_size: 3,
  proposal_prompt: {},
  parent_prompt: {},
  subsample_ids: [],
  per_example_parent: [],
  per_example_proposal: [],
};

async function mount(candidates: Array<ReturnType<typeof candidate>>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const opened: string[] = [];
  const render = (list: Array<ReturnType<typeof candidate>>) =>
    React.act(async () =>
      root.render(
        <TooltipProvider>
          <TrajectoryTree
            layout={layoutTrajectory(list, [REJECTED])}
            layoutWithoutRejected={layoutTrajectory(list)}
            selectedId="1"
            newestId={null}
            scoreDecimals={3}
            onSelectCandidate={(id) => opened.push(id)}
            onSelectRejected={(id) => opened.push(`rejected ${id}`)}
          />
        </TooltipProvider>,
      ),
    );
  await render(candidates);
  const items = () => [...container.querySelectorAll<SVGGElement>('[role="treeitem"]')];
  const press = (key: string) =>
    React.act(async () => {
      document.activeElement!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
      );
    });
  const close = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { container, items, opened, press, render, close };
}

const focused = () => document.activeElement?.getAttribute("data-tree-key");

void test("one node takes Tab, arrows move between nodes and rejected proposals, Enter and Space open", async () => {
  const tree = await mount([candidate(0, null, 0.01), candidate(1, 0, 0.5)]);
  const stops = tree.items().filter((item) => item.getAttribute("tabindex") === "0");
  assert.deepEqual(stops.map((item) => item.dataset.treeKey), ["c:1"]);
  await React.act(async () => stops[0]!.focus());
  await tree.press("Enter");
  await tree.press("ArrowUp");
  assert.equal(focused(), "c:0");
  await tree.press(" ");
  await tree.press("ArrowDown");
  await tree.press("End");
  assert.equal(focused(), "r:r1");
  await tree.press("Enter");
  assert.deepEqual(tree.opened, ["1", "0", "rejected r1"]);
  assert.deepEqual(
    tree.items().filter((item) => item.getAttribute("tabindex") === "0").map((item) => item.dataset.treeKey),
    ["r:r1"],
  );
  await tree.close();
});

void test("the score arc is as long as the score, also for a very low one", async () => {
  const tree = await mount([candidate(0, null, 0.01), candidate(1, 0, 0.5)]);
  const arcs = [...tree.container.querySelectorAll("[data-score-arc]")].map((arc) =>
    Number(arc.getAttribute("stroke-dasharray")!.split(" ")[0]),
  );
  assert.deepEqual(arcs, [0.01, 0.5]);
  await tree.close();
});

void test("a new candidate keeps the framing after the user zoomed, and refits before that", async () => {
  const many = Array.from({ length: 12 }, (_, i) => candidate(i, i === 0 ? null : i - 1, i / 20));
  const tree = await mount(many.slice(0, 8));
  const transform = () => tree.container.querySelector('[role="tree"]')!.getAttribute("transform");
  const before = transform();
  await tree.render(many.slice(0, 9));
  assert.notEqual(transform(), before);
  await React.act(async () => {
    tree.container.querySelector<HTMLButtonElement>("[data-trajectory-controls] button")!.click();
  });
  const zoomed = transform();
  await tree.render(many);
  assert.equal(transform(), zoomed);
  await tree.close();
});

void test("a drag starts from the present view when a candidate arrives after the press", async () => {
  const many = Array.from({ length: 9 }, (_, i) => candidate(i, i === 0 ? null : i - 1, i / 20));
  const tree = await mount(many.slice(0, 8));
  const at = () =>
    tree.container
      .querySelector('[role="tree"]')!
      .getAttribute("transform")!
      .match(/-?[\d.]+/g)!
      .slice(0, 2)
      .map(Number);
  const pointer = (type: string, clientY: number, buttons = 1) =>
    React.act(async () => {
      tree.container
        .querySelector('[role="tree"]')!
        .dispatchEvent(
          new dom.window.MouseEvent(type, { bubbles: true, clientX: 100, clientY, button: 0, buttons }),
        );
    });
  await pointer("pointerdown", 300);
  await tree.render(many);
  const [x, y] = at();
  await pointer("pointermove", 306);
  assert.deepEqual(at(), [x, y! + 6]);
  await pointer("pointerup", 306, 0);
  // A release that went elsewhere: the next move has no button down.
  await pointer("pointerdown", 300);
  await pointer("pointermove", 400, 0);
  assert.deepEqual(at(), [x, y! + 6]);
  await tree.close();
});

void test("a run's decimals cover its candidates, its rejected proposals and its result", () => {
  const event = (name: string, metrics: Record<string, unknown>) => ({
    event: name,
    metrics,
    timestamp: "2026-01-01T00:00:00Z",
  });
  const events = [event("candidate", { score: 0.5 }), event("minibatch_feedback", { score: 0.12345 })];
  assert.equal(runScoreDecimals({ progress_events: events }), 1);
  events.push(event("candidate_rejected", { proposal_score: 0.539, parent_score: 0.6 }));
  assert.equal(runScoreDecimals({ progress_events: events }), 3);
  assert.equal(runScoreDecimals({}), 0);
});
