/*
 * Mounts the star row of the help area on a fake engine in jsdom. star-row.render.test.ts runs
 * this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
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
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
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
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ToastContainer } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { StarRow } = await import("./StarRow");

after(() => dom.window.close());

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const page = () => document.body.textContent ?? "";
const named = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, a, [role=radio]")].find(
    (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() === name,
  );
async function click(name: string) {
  const el = named(name);
  assert.ok(el, `"${name}" shows`);
  React.act(() => el.click());
  await settle();
}

/** The engine's refusal of one call. */
class Refusal {
  readonly code: string;
  readonly reason?: string;
  constructor(code: string, reason?: string) {
    this.code = code;
    this.reason = reason;
  }
}
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) => calls.filter(([each]) => each === name).map(([, ...args]) => args);
let unmount = () => {};
afterEach(() => unmount());

/** Shows the part on a fake engine. Give the answers by `group/method`. */
async function mount(node: React.ReactNode, answers: Record<string, (...args: never[]) => unknown>, local = true) {
  calls = [];
  localStorage.clear();
  Object.assign(dom.window, { __APP_ENV__: { localMode: local } });
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status")) return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    const value = await answers[name]?.(...args);
    return value instanceof Refusal
      ? Response.json({ code: value.code, message: "raw engine text", reason: value.reason }, { status: 409 })
      : Response.json({ result: value ?? null });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        {node}
        <ToastContainer />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
    unmount = () => {};
  };
  await settle();
}

void test("the star is given only on a click", async () => {
  await mount(<StarRow />, { "sourceControl/starred": () => false, "sourceControl/star": () => true });
  assert.deepEqual(of("sourceControl/star"), []);
  await click(msg("settings.star.give"));
  assert.deepEqual(of("sourceControl/star"), [[]]);
  assert.ok(page().includes(msg("settings.star.done")));
});

void test("a star that GitHub did not take is not shown as given", async () => {
  await mount(<StarRow />, { "sourceControl/starred": () => false, "sourceControl/star": () => false });
  await click(msg("settings.star.give"));
  assert.ok(page().includes(msg("settings.star.failed")), page());
  assert.ok(!page().includes(msg("settings.star.done")));
});

void test("there is no row without a GitHub login, and no button after a star", async () => {
  await mount(<StarRow />, { "sourceControl/starred": () => new Refusal("refused") });
  assert.equal(page().includes(msg("settings.star.label")), false);
  unmount();
  await mount(<StarRow />, { "sourceControl/starred": () => true });
  assert.ok(page().includes(msg("settings.star.done")));
  assert.equal(named(msg("settings.star.give")), undefined);
});
