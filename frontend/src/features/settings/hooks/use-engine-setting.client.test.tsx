/*
 * Runs the hook of the engine settings against a fake engine whose answers can wait.
 * use-engine-setting.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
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
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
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
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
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
  localMode: true,
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
/** The reads that wait for their answer, when the test holds them. */
let held: Array<(value: string) => void> | null = null;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname === "/local/engine/status") return json({ state: "ready" });
  if (pathname !== "/local/engine/v1/group/get") return json({});
  const waiting = held;
  return json({ result: waiting ? await new Promise((done) => waiting.push(done)) : "first" });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) {
      return { format: "module", source: "export {};", shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { useEngineSetting } = await import("./use-engine-setting");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
let setting: ReturnType<typeof useEngineSetting<string>>;
function Setting() {
  const own = useEngineSetting<string>("group", "get");
  React.useEffect(() => {
    setting = own;
  });
  return null;
}
let unmount = async () => {};
beforeEach(async () => {
  held = null;
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await act(() => root.render(<Setting />));
  unmount = () => act(() => root.unmount());
  assert.equal(setting.value, "first");
});
afterEach(() => unmount());

/** Starts a change, and gives the ways to end its save. */
async function change(next: string) {
  let end = { save: () => {}, refuse: () => {} };
  await act(
    () =>
      void setting.change(
        next,
        () =>
          new Promise((resolve, reject) => {
            end = { save: () => resolve(next), refuse: () => reject(new Error("raw")) };
          }),
      ),
  );
  return end;
}

void test("a read that began before a change does not undo it", async () => {
  held = [];
  await act(() => void setting.reload());
  const second = await change("second");
  await act(second.save);
  await act(() => held![0]!("older"));
  assert.equal(setting.value, "second");
  // A read that began after the change counts.
  await act(() => void setting.reload());
  await act(() => held![1]!("third"));
  assert.equal(setting.value, "third");
});

void test("a refused change goes back to the last saved value, not to one that waits", async () => {
  const second = await change("second");
  const third = await change("third");
  await act(second.refuse);
  assert.equal(setting.value, "third");
  await act(third.refuse);
  assert.equal(setting.value, "first");
});

void test("a refused change keeps the change that the engine saved before it", async () => {
  const second = await change("second");
  const third = await change("third");
  await act(third.refuse);
  await act(second.save);
  assert.equal(setting.value, "second");
});
