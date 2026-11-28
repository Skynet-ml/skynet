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
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { matchMedia });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const stepLoads: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.includes("/steps")) stepLoads.push(url);
  const page = { agents: [{ agent_id: "loop", step_count: 0 }], agent_id: "loop", steps: [], has_more: false, next_after_seq: -1 };
  return new Response(JSON.stringify(page), { status: 200, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { CandidateImplementation } = await import("./CandidateImplementation");

after(() => dom.window.close());

const WINDOW = { label: "3", after: "2026-01-01T00:00:00Z", until: "2026-01-01T00:10:00Z", treeId: null, lane: null };

void test("a new window with the same values does not load the steps again", async () => {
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
