import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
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
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
};

type Answer = { path: string; resolve: (body: unknown) => void; fail: () => void };
const gets: Answer[] = [];
globalThis.fetch = ((input: RequestInfo | URL) =>
  new Promise<Response>((done) => {
    const answer = (body: unknown, status: number) =>
      done(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      );
    gets.push({
      path: new URL(String(input), "https://api.example.test").pathname,
      resolve: (body) => answer(body, 200),
      fail: () => answer({ detail: "no" }, 404),
    });
  })) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { msg } = await import("@/shared/lib/messages");
const { StorageCategoryDrawer } = await import("./StorageCategoryDrawer");
const { StorageMeter } = await import("./StorageMeter");

after(() => dom.window.close());

const settle = () => React.act(async () => new Promise<void>((done) => setTimeout(done, 20)));
const page = () => document.body.textContent!;
const last = (path: string) => {
  const found = gets.filter((get) => get.path.endsWith(path)).at(-1);
  assert.ok(found, `a request for ${path}`);
  return found;
};
const answer = async (get: Answer, body?: unknown) => {
  if (body === undefined) get.fail();
  else get.resolve(body);
  await settle();
};
const items = (name: string) => ({ items: [{ id: name, type: "dataset", name, bytes: 10 }] });

async function mounted(
  body: (show: (node: React.ReactNode) => Promise<void>, root: HTMLElement) => Promise<void>,
) {
  gets.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await body(async (node) => {
      await React.act(async () =>
        root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
      );
    }, container);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}
const drawer = (category: string | null) => (
  <StorageCategoryDrawer category={category} onClose={() => {}} onChanged={() => {}} />
);

void test("a failed list shows an error with a retry, not an empty category", () =>
  mounted(async (show) => {
    await show(drawer("datasets"));
    assert.ok(!page().includes(msg("storage.items.empty")));
    await answer(last("/categories/datasets"));
    assert.ok(page().includes(msg("storage.items.error")));
    assert.ok(!page().includes(msg("storage.items.empty")));
    const retry = [...document.querySelectorAll("button")].find(
      (node) => node.textContent === msg("settings.retry"),
    );
    await React.act(async () => retry!.click());
    assert.ok(!page().includes(msg("storage.items.error")));
    await answer(last("/categories/datasets"), items("first set"));
    assert.ok(page().includes("first set"));
  }));

void test("another category drops the old rows, and a late answer does not return them", () =>
  mounted(async (show) => {
    await show(drawer("datasets"));
    const late = last("/categories/datasets");
    await show(drawer("agent_chats"));
    await answer(late, items("old set"));
    assert.ok(!page().includes("old set"));
    await answer(last("/categories/agent_chats"), items("new chat"));
    assert.ok(page().includes("new chat"));
    await show(drawer("optimizations"));
    assert.ok(!page().includes("new chat"));
  }));

void test("a long load shows its time", async () => {
  let now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  try {
    await mounted(async (show) => {
      await show(drawer("staged_uploads"));
      assert.equal(document.querySelector('[role="progressbar"]'), null);
      now = 5000;
      await React.act(async () => mock.timers.tick(5000));
      assert.ok(document.querySelector('[role="progressbar"]'));
    });
  } finally {
    mock.timers.reset();
    mock.restoreAll();
  }
});

void test("the meter holds a place only after an answer with a budget, and not after a failure", async () => {
  const usage = { used_bytes: 5, quota_bytes: 10, categories: [] };
  const bones = (root: HTMLElement) => root.querySelector('[aria-hidden="true"]') !== null;
  await mounted(async (show, root) => {
    await show(<StorageMeter />);
    assert.ok(!bones(root), "no known shape yet");
    await answer(last("/usage/storage"), usage);
    assert.ok(root.querySelector("a"));
  });
  await mounted(async (show, root) => {
    await show(<StorageMeter />);
    assert.ok(bones(root), "the last answer had a budget");
    await answer(last("/usage/storage"));
    assert.equal(root.textContent, "");
    assert.ok(!bones(root));
  });
});
