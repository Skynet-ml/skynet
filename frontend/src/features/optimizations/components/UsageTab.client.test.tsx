/*
 * Mounts the Usage tab in jsdom. UsageTab.render.test.ts runs this file through
 * jiti inside `npm run test:unit`. The strings render as their message keys.
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
class Observer {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  SVGElement: dom.window.SVGElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  customElements: dom.window.customElements,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  ResizeObserver: Observer,
  IntersectionObserver: Observer,
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.assign(dom.window, { matchMedia: globalThis.matchMedia });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const realFetch = globalThis.fetch;
let rows: unknown[] = [];
globalThis.fetch = (async () =>
  Response.json({ rows, settling: false, proposer: true, own_key: true })) as typeof fetch;
after(() => {
  globalThis.fetch = realFetch;
  dom.window.close();
});

const { createRoot } = await import("react-dom/client");
const { UsageTab } = await import("./UsageTab");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");

const row = (role: string, over: Record<string, unknown>) => ({
  role,
  model: "gpt",
  stage: null,
  candidate: null,
  billing: "own_key",
  charged_cents: 0,
  calls: 1,
  input_tokens: 0,
  output_tokens: 0,
  ...over,
});

/** The table as header and row texts, once the usage response is in. */
async function table(next: unknown[], id: string): Promise<{ head: string[]; body: string[][] }> {
  rows = next;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <UsageTab job={{ optimization_id: id, status: "success" } as never} />
      </TooltipProvider>,
    );
  });
  await React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
  const cells = (tr: Element) => [...tr.children].map((cell) => cell.textContent ?? "");
  const result = {
    head: cells(container.querySelector("thead tr")!),
    body: [...container.querySelectorAll("tbody tr, tfoot tr")].map(cells),
  };
  await React.act(async () => root.unmount());
  container.remove();
  return result;
}

const OWN_KEY = "usage_tab.own_key.cost";
const UNKNOWN = "localUsage.valueUnknown";

void test("an own key's cost has its own column and stays out of the charged total", async () => {
  const { head, body } = await table(
    [
      row("task", { own_key_cost_cents: 250, input_tokens: 1000, output_tokens: 50 }),
      row("proposer", { billing: "skynet", charged_cents: 40, input_tokens: 10 }),
    ],
    "run-known",
  );
  const own = head.findIndex((label) => label.includes(OWN_KEY));
  assert.ok(own > 0, JSON.stringify(head));
  const total = body.at(-1)!;
  assert.equal(total[own], "$2.50");
  assert.ok(total.includes("$0.40"), JSON.stringify(total));
  assert.ok(!total.includes("$2.90"), JSON.stringify(total));
});

void test("a call that reported nothing makes the row and the total unknown", async () => {
  const { head, body } = await table(
    [
      row("task", { own_key_cost_cents: null, calls_without_usage: 1 }),
      row("proposer", { own_key_cost_cents: 250, input_tokens: 77 }),
    ],
    "run-unknown",
  );
  const own = head.findIndex((label) => label.includes(OWN_KEY));
  assert.equal(body.at(-1)![own], UNKNOWN);
  assert.ok(!body.at(-1)!.includes("77"), JSON.stringify(body));
  assert.ok(body.some((cells) => cells[own] === "$2.50"));
});

void test("a run on credits only has no column for an own key", async () => {
  const { head } = await table(
    [row("task", { billing: "skynet", charged_cents: 40 })],
    "run-credits",
  );
  assert.ok(!head.some((label) => label.includes(OWN_KEY)));
});

void test("a reader who does not get the own-key cost sees no column for it", async () => {
  const { head, body } = await table([row("task", { input_tokens: 77 })], "run-shared");
  assert.ok(!head.some((label) => label.includes(OWN_KEY)), JSON.stringify(head));
  assert.ok(!body.flat().includes(UNKNOWN), JSON.stringify(body));
  assert.ok(body.at(-1)!.includes("77"), JSON.stringify(body));
});

void test("a long first read shows its wait outside the status, and only a good one teaches its time", async () => {
  const plain = globalThis.fetch;
  let answer = (_status: number) => {};
  globalThis.fetch = (() =>
    new Promise<Response>((resolve) => {
      answer = (status) =>
        resolve(
          Response.json({ rows: [], settling: false, proposer: true, own_key: true }, { status }),
        );
    })) as typeof fetch;
  let now = 0;
  const clock = mock.method(performance, "now", () => now);
  localStorage.clear();
  resetLayoutHintsForTests();
  try {
    for (const [status, learned] of [
      [404, null],
      [200, 6000],
    ] as const) {
      const container = document.createElement("div");
      document.body.append(container);
      const root = createRoot(container);
      await React.act(async () =>
        root.render(
          <TooltipProvider>
            <UsageTab job={{ optimization_id: `run-wait-${status}`, status: "success" } as never} />
          </TooltipProvider>,
        ),
      );
      now += 6000;
      // A tick of the wait shows its line.
      await React.act(async () => new Promise((resolve) => setTimeout(resolve, 700)));
      const line = container.querySelector('[role="progressbar"]');
      assert.ok(line, "the bones show no wait line");
      assert.equal(line.closest('[role="status"]'), null);
      await React.act(async () => {
        answer(status);
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      assert.equal(container.querySelector('[role="progressbar"]'), null);
      assert.equal(expectedWait("run-usage"), learned, `status ${status}`);
      await React.act(async () => root.unmount());
      container.remove();
    }
  } finally {
    clock.mock.restore();
    globalThis.fetch = plain;
  }
});
