/* Settings > Chat on a mounted page. chat-tab.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  HTMLInputElement: dom.window.HTMLInputElement,
  NodeFilter: dom.window.NodeFilter,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  KeyboardEvent: dom.window.KeyboardEvent,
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

const env = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { CustomFrontendSetting } = await import("./CustomFrontendSetting");

type State = { source: string | null; unavailable: boolean };
const calls: string[] = [];
let listener: ((state: State) => void) | null = null;
const desktop = (state: State) => ({
  customInterface: {
    state: async () => state,
    use: async (source: string) => (calls.push(`use ${source}`), { source, unavailable: true }),
    retry: async () => (calls.push("retry"), { source: "http://localhost:5173", unavailable: false }),
    restore: async () => (calls.push("restore"), { source: null, unavailable: false }),
    onChanged: (run: (state: State) => void) => {
      listener = run;
      return () => (listener = null);
    },
  },
});
const setDesktop = (value: unknown) => Object.assign(dom.window, { skynetDesktop: value });

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  setDesktop(undefined);
  env.localMode = true;
  calls.length = 0;
});
after(() => dom.window.close());

const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider><CustomFrontendSetting /></TooltipProvider>));
  await settle();
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}
const button = (label: string) =>
  [...document.querySelectorAll("button")].find((one) => (one.getAttribute("aria-label") ?? one.textContent) === label)!;
const click = async (label: string) => {
  await React.act(async () => button(label).click());
  await settle();
};

void test("there is no row without the desktop app, and none in remote mode", async () => {
  assert.equal((await mount()).textContent, "");
  setDesktop(desktop({ source: null, unavailable: false }));
  env.localMode = false;
  assert.equal((await mount()).textContent, "");
});

void test("a source is used only after the user trusts it, and a failed one says so", async () => {
  setDesktop(desktop({ source: null, unavailable: false }));
  const view = await mount();
  const field = view.querySelector("input")!;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, "http://localhost:5173");
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await click(msg("custom_frontends.use"));
  assert.deepEqual(calls, []);
  await click(msg("custom_frontends.trust"));
  assert.deepEqual(calls, ["use http://localhost:5173"]);
  assert.match(view.textContent, new RegExp(msg("custom_frontends.unavailable").slice(0, 20)));
  await click(msg("custom_frontends.retry"));
  assert.match(view.textContent, new RegExp(msg("custom_frontends.active")));
  await click(msg("custom_frontends.restore"));
  assert.deepEqual(calls, ["use http://localhost:5173", "retry", "restore"]);
  assert.ok(view.querySelector("input"));
});

void test("the way back in the app menu shows in the row", async () => {
  setDesktop(desktop({ source: "/tmp/page", unavailable: false }));
  const view = await mount();
  assert.match(view.textContent, /\/tmp\/page/);
  await React.act(async () => listener!({ source: null, unavailable: false }));
  assert.ok(view.querySelector("input"));
});
