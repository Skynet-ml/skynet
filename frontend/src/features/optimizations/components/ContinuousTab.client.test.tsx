/*
 * Mounts the Scheduled run tab in jsdom. ContinuousTab.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ContinuousCycle, ContinuousPlan } from "@/shared/types/continuous";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");


registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ContinuousTab } = await import("./ContinuousTab");

const plan: ContinuousPlan = {
  id: "p1",
  source_optimization_id: "run",
  incumbent_optimization_id: "run",
  status: "active",
  pause_reason: null,
  schedule: {
    frequency: "daily",
    every: 1,
    time: "09:00",
    weekdays: [0],
    month_day: 1,
    timezone: "UTC",
  },
  next_check_at: "2099-01-02T09:00:00Z",
  upcoming_checks: ["2099-01-02T09:00:00Z"],
  permitted: { task_model: false, reflection_model: false },
  cycle_budget_cents: 500,
  usage: {
    month: "2026-12",
    limit_cents: null,
    committed_cents: 0,
    resets_at: "2027-01-01T00:00:00Z",
  },
  cycles: [],
};
const cycle: ContinuousCycle = {
  id: "c1",
  slot: "2026-12-23T09:00:00Z",
  month: "2026-12",
  status: "checking",
  changes: [],
  detail_code: null,
  detail_params: {},
  snapshot: null,
  optimization_id: null,
  incumbent_score: null,
  candidate_score: null,
  spent_cents: null,
  created_at: "2026-12-23T09:00:00Z",
};

let server: ContinuousPlan = plan;
let sent: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const method = init?.method ?? "GET";
  if (method === "GET") return Response.json({ plan: server, eligible: true });
  sent.push(`${method} ${pathname}`);
  return Response.json(server);
}) as typeof fetch;

beforeEach(() => {
  server = plan;
  sent = [];
});
after(() => dom.window.close());

const tick = () => React.act(() => new Promise((r) => setTimeout(r, 30)));

async function open(shown: ContinuousPlan) {
  server = shown;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ContinuousTab optimizationId="run" />
      </TooltipProvider>,
    ),
  );
  await tick();
  return { container, unmount: () => React.act(async () => root.unmount()) };
}

const button = (root: ParentNode, label: string) =>
  [...root.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === label,
  );

void test("Run now checks the plan once, also while it is paused", async () => {
  for (const status of ["active", "paused"] as const) {
    sent = [];
    const { container, unmount } = await open({
      ...plan,
      status,
      pause_reason: status === "paused" ? "user" : null,
    });
    await React.act(async () => button(container, "Run now")!.click());
    await tick();
    assert.deepEqual(sent, ["POST /continuous/p1/run"]);
    assert.ok(container.querySelector("[role=switch]"));
    await unmount();
  }
});

void test("Run now waits while a check, its run or its review is open", async () => {
  for (const status of ["checking", "optimizing", "awaiting_review"] as const) {
    const { container, unmount } = await open({ ...plan, cycles: [{ ...cycle, status }] });
    assert.equal(button(container, "Run now")?.disabled, true, status);
    await unmount();
  }
  const { container, unmount } = await open({ ...plan, cycles: [{ ...cycle, status: "failed" }] });
  assert.equal(button(container, "Run now")?.disabled, false);
  await unmount();
});

void test("a finished one-time plan says Completed and can take a new time or run again", async () => {
  const { container, unmount } = await open({
    ...plan,
    status: "ended",
    pause_reason: "completed",
    schedule: { ...plan.schedule, frequency: "once", extra: ["2026-12-23T09:00"] },
    next_check_at: null,
    upcoming_checks: [],
  });
  assert.match(container.textContent ?? "", /Completed/);
  assert.doesNotMatch(container.textContent ?? "", /Did not start/);
  assert.equal(container.querySelector("[role=switch]"), null);
  assert.ok(button(container, "Run now"));
  assert.ok(button(container, "Edit"));
  await unmount();
});

void test("a plan whose first run failed still says that it did not start", async () => {
  const { container, unmount } = await open({
    ...plan,
    status: "ended",
    pause_reason: "failed",
    next_check_at: null,
    upcoming_checks: [],
  });
  assert.match(container.textContent ?? "", /Did not start/);
  assert.equal(button(container, "Run now"), undefined);
  await unmount();
});
