/*
 * Mounts a candidate's replay in jsdom (SKY-1022).
 * candidate-implementation.render.test.ts runs this file through jiti inside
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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// The icon library's styles read matchMedia at import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
});
// jsdom has no ResizeObserver; the step list only measures with it.
class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(dom.window, { matchMedia, ResizeObserver });
Object.assign(globalThis, { matchMedia, ResizeObserver });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const stepLoads: string[] = [];
// Each test sets the page that a step load gets. A test can hold a load open.
let respond: () => Promise<unknown> = async () => page([], false);
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.includes("/steps")) stepLoads.push(url);
  return new Response(JSON.stringify(await respond()), { status: 200, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

function page(steps: unknown[], hasMore: boolean) {
  return { agents: [{ agent_id: "loop", step_count: steps.length }], agent_id: "loop", steps, has_more: hasMore, next_after_seq: steps.length };
}

function command(seq: number) {
  return {
    step_id: `s${seq}`,
    seq,
    kind: "command",
    tree_id: null,
    created_at: `2026-01-01T00:0${seq}:00Z`,
    command: `echo ${seq}`,
    output: "",
    response: null,
    call: null,
    exit_code: 0,
    truncated: false,
  };
}

const { createRoot } = await import("react-dom/client");
const { CandidateImplementation } = await import("./CandidateImplementation");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

after(() => dom.window.close());

const WINDOW = { label: "3", after: "2026-01-01T00:00:00Z", until: "2026-01-01T00:10:00Z", treeId: null, lane: null };

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <CandidateImplementation optimizationId="run-1" window={{ ...WINDOW }} />
      </TooltipProvider>,
    ),
  );
  return { container, root };
}

void test("a new window with the same values does not load the steps again", async () => {
  stepLoads.length = 0;
  respond = async () => page([], false);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (window: typeof WINDOW) =>
    React.act(async () => root.render(<CandidateImplementation optimizationId="run-1" window={window} />));

  await show({ ...WINDOW });
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await show({ ...WINDOW });
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await show({ ...WINDOW, until: "2026-01-01T00:20:00Z" });
  assert.equal(stepLoads.length, 2, stepLoads.join("\n"));

  await React.act(async () => root.unmount());
  container.remove();
});

void test("the step counter fills in its numbers", async () => {
  respond = async () => page([command(1), command(2)], false);
  const { container, root } = await mount();
  const text = container.textContent ?? "";
  assert.match(text, /Step 2 of 2/);
  assert.doesNotMatch(text, /[{}]/);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("an unmount stops the load before the next page", async () => {
  stepLoads.length = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  respond = async () => {
    await held;
    return page([command(1)], true);
  };
  const { container, root } = await mount();
  assert.equal(stepLoads.length, 1);
  await React.act(async () => root.unmount());
  release();
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  container.remove();
});
