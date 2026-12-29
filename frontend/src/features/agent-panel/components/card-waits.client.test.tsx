/*
 * Mounts the /hooks card and the library dataset card in jsdom for their slow loads.
 * card-waits.render.test.ts runs this file through jiti inside `npm run test:unit`.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { DatasetSummary } from "@/shared/lib/api";

// The dataset picker's skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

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
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { HooksCard } = await import("./HooksCard");
const { LibraryDatasetCard } = await import("./LibraryDatasetCard");

after(() => dom.window.close());

/** A clock that the test moves, for the progress of a long wait. */
function clock(t: TestContext) {
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  return (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
}

const DATASET: DatasetSummary = {
  id: "d-1",
  name: "Invoices",
  source: "upload",
  row_count: 1,
  column_count: 1,
  byte_size: 10,
  content_hash: "h",
  owner_username: "owner",
  role: "owner",
  created_at: "2026-12-24T00:00:00Z",
  updated_at: "2026-12-24T00:00:00Z",
};
const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "content-type": "application/json" } });
const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
const text = () => document.body.textContent ?? "";
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.textContent?.includes(label) || b.getAttribute("aria-label") === label,
  );

async function mount(node: React.ReactNode) {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
}

void test("a slow hooks list shows its time, and only a list that loads teaches the next", async (t) => {
  const pass = clock(t);
  let answer: (res: Response) => void = () => {};
  globalThis.fetch = (() => new Promise((resolve) => (answer = resolve))) as typeof fetch;
  const card = (account: string) => (
    <HooksCard provider="codex" folder="/work" account={account} onClose={() => {}} />
  );
  let unmount = await mount(card("a"));
  assert.match(text(), /Loading/);
  await pass(8000);
  assert.match(text(), /0:08/);
  await React.act(async () => answer(json({ hooks: [], failed: true })));
  await flush();
  assert.ok(document.querySelector('[role="alert"]'));
  await React.act(async () => document.querySelector<HTMLButtonElement>('[role="alert"] button')!.click());
  await pass(20_000);
  assert.match(text(), /0:20/, "the failed list gives no estimate");
  await React.act(async () => answer(json({ hooks: [], failed: false })));
  await flush();
  assert.equal(document.querySelector('[role="progressbar"]'), null);
  await unmount();
  unmount = await mount(card("b"));
  await pass(5000);
  assert.match(text(), /about 15 sec left/);
  await unmount();
});

void test("a picked dataset that loads slowly shows its time until its rows arrive", async (t) => {
  const pass = clock(t);
  let answer: (res: Response) => void = () => {};
  globalThis.fetch = ((input: RequestInfo | URL) =>
    String(input).includes("/rows")
      ? new Promise((resolve) => (answer = resolve))
      : Promise.resolve(json({ datasets: [DATASET] }))) as typeof fetch;
  const confirmed: string[] = [];
  const unmount = await mount(
    <LibraryDatasetCard
      call={{
        id: "c",
        tool: "request_user_dataset_from_library",
        reason: "",
        status: "done",
        startedAt: 0,
        endedAt: 1,
      }}
      alreadyConfirmed={false}
      onConfirm={(dataset) => confirmed.push(dataset.sourceDatasetId)}
    />,
  );
  await React.act(async () => document.querySelector<HTMLButtonElement>("button")!.click());
  await flush();
  await React.act(async () => button("Invoices")!.click());
  await flush();
  await pass(8000);
  assert.match(text(), /0:08/);
  await React.act(async () =>
    answer(json({ columns: ["q"], rows: [], row_count: 0, column_schema: null })),
  );
  await flush();
  assert.deepEqual(confirmed, ["d-1"]);
  assert.equal(document.querySelector('[role="progressbar"]'), null);
  await unmount();
});
