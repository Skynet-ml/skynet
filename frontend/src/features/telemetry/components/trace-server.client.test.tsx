/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { TraceServer } from "@/features/local-engine/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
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
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  "trace_server.traces": "Traces",
  "trace_server.metrics": "Metrics",
  "trace_server.logs": "Logs",
  "trace_server.off": "Off",
  "trace_server.not_checked": "Not checked",
  "trace_server.not_saved": "Not saved",
  "trace_server.connected": "Connected in {count} ms",
  "trace_server.rejected": "Refused with {status}",
  "trace_server.unreachable": "Not reachable",
  "trace_server.wrong": "Wrong address",
  "trace_server.test_name": "Test {name}",
  "trace_server.save": "Save",
  "trace_server.discard": "Discard",
  "trace_server.restart": "Restart Skynet",
};

/** What the chat engine answers. A test replaces it. */
let state = "ready";
let answer: (method: string, args: unknown[]) => { status?: number; body: unknown };
let calls: Array<{ method: string; args: unknown[] }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  const reply = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  if (pathname === "/local/engine/status") return reply({ state, message: "" });
  const method = pathname.replace("/local/engine/v1/", "");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  calls.push({ method, args });
  const { body, status } = answer(method, args);
  return reply(body, status);
}) as typeof fetch;

let toasts: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toasts.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TraceServerSettings } = await import("./TraceServerSettings");

after(() => dom.window.close());
let unmount: (() => void) | null = null;
afterEach(() => {
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  dom.window.localStorage.clear();
  calls = [];
  state = "ready";
  delete testWindow.__APP_ENV__;
});

const settle = () => new Promise((done) => setTimeout(done, 20));
async function mount({ local = true } = {}) {
  if (local) testWindow.__APP_ENV__ = { localMode: true };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(<TraceServerSettings />);
  });
  await React.act(settle);
  unmount = () => React.act(() => root.unmount());
  return container;
}
const button = (name: string) => {
  const found = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (item) => item.getAttribute("aria-label") === name || item.textContent?.trim() === name,
  );
  assert.ok(found, `no button ${name}`);
  return found;
};
const click = (name: string) =>
  React.act(async () => {
    button(name).click();
    await settle();
  });

const TRACES = "http://localhost:4318/v1/traces";
const server = (saved: Partial<TraceServer["saved"]> = {}, running = saved): TraceServer => {
  const off = { traces: "", metrics: "", logs: "" };
  return { saved: { ...off, ...saved }, running: { ...off, ...running } };
};
const type = (name: string, value: string) =>
  React.act(async () => {
    const field = document.querySelector<HTMLInputElement>(`input[aria-label="${name}"]`);
    assert.ok(field, `no field ${name}`);
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    await settle();
  });

void test("the web app shows nothing and asks nothing", async () => {
  assert.equal((await mount({ local: false })).textContent, "");
  assert.deepEqual(calls, []);
});

void test("without an address each signal is off, and opening the page contacts no server", async () => {
  answer = () => ({ body: { result: server() } });
  const page = await mount();
  assert.equal(page.textContent?.match(/Off/g)?.length, 3);
  assert.ok(button("Test Traces").disabled);
  assert.deepEqual(calls.map(({ method }) => method), ["traceServer/read"]);
});

void test("a check uses the typed address and shows the answer; a new address forgets it", async () => {
  answer = (method) => ({
    body: { result: method === "traceServer/check" ? { state: "connected", milliseconds: 12 } : server() },
  });
  const page = await mount();
  await type("Traces", TRACES);
  assert.match(page.textContent ?? "", /Not saved/);
  await click("Test Traces");
  assert.deepEqual(calls.at(-1), { method: "traceServer/check", args: ["traces", TRACES] });
  assert.match(page.textContent ?? "", /Connected in 12 ms/);
  answer = () => ({ body: { result: { state: "rejected", status: 401 } } });
  await click("Test Traces");
  assert.match(page.textContent ?? "", /Refused with 401/);
  await type("Traces", `${TRACES}/other`);
  assert.doesNotMatch(page.textContent ?? "", /Refused/);
});

void test("only changed addresses are saved, and the page says that a restart is needed", async () => {
  answer = (method) => ({
    body: { result: method === "traceServer/save" ? server({ traces: TRACES }, {}) : server() },
  });
  const page = await mount();
  await type("Traces", "localhost:4318");
  assert.match(page.textContent ?? "", /Wrong address/);
  assert.ok(button("Save").disabled);
  await type("Traces", ` ${TRACES} `);
  await click("Save");
  assert.deepEqual(calls.at(-1), { method: "traceServer/save", args: [{ traces: TRACES }] });
  assert.match(page.textContent ?? "", /Restart Skynet/);
  assert.doesNotMatch(page.textContent ?? "", /Discard/);
});

void test("a failed save keeps the text, and Discard brings the saved address back", async () => {
  toasts = [];
  answer = (method) =>
    method === "traceServer/save"
      ? { status: 503, body: { code: "disconnected", message: "raw" } }
      : { body: { result: server({ logs: "http://logs.test/" }) } };
  const page = await mount();
  await type("Logs", "");
  await click("Save");
  assert.equal(toasts.length, 1);
  assert.doesNotMatch(toasts.join() + page.textContent, /raw/);
  const field = document.querySelector<HTMLInputElement>('input[aria-label="Logs"]')!;
  assert.equal(field.value, "");
  await click("Discard");
  assert.equal(field.value, "http://logs.test/");
});
