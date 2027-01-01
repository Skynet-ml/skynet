import assert from "node:assert/strict";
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
  BroadcastChannel: undefined,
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

/** What the backend answers. A test replaces it. */
let answer: (level?: string) => { status?: number; body?: unknown };
const puts: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname !== "/local/data-receiver") return new Response("{}", { status: 200 });
  const level = init?.body ? (JSON.parse(String(init.body)) as { level: string }).level : undefined;
  if (level) puts.push(level);
  const { status = 200, body = {} } = answer(level);
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { TelemetryRow } = await import("./TelemetryRow");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
const page = () => document.body.textContent ?? "";
const click = (text: string) =>
  act(() =>
    [...document.querySelectorAll<HTMLElement>("button")].filter((one) => one.textContent?.trim() === text).at(-1)!.click(),
  );
const press = (target: Element, key: string) =>
  act(() => {
    target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
async function pick(text: string) {
  const menu = document.querySelector<HTMLElement>(`[role="combobox"]`)!;
  menu.focus();
  await press(menu, "Enter");
  await press([...document.querySelectorAll("[role=option]")].find((one) => one.textContent?.trim() === text)!, "Enter");
}

void test("with a receiver the row names it, asks before it sends, and keeps the backend's level", async () => {
  const receiver = "data.example.test";
  let level = "off";
  let broken = false;
  answer = (next) => {
    if (broken) return { status: 400 };
    level = next ?? level;
    return { body: { receiver, level } };
  };
  const saved: string[] = [];
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  // A choice from before the address existed does not start the sending.
  await act(() => root.render(<TelemetryRow level="full" onChange={(next) => saved.push(next)} />));
  assert.ok(page().includes(msg("telemetry.hint_off")), page());

  await pick(msg("telemetry.minimal"));
  const question = `${formatMsg("telemetry.sends_to", { host: receiver })} ${msg("telemetry.fields_minimal")}`;
  assert.ok(page().includes(msg("telemetry.confirm_send_title")), page());
  assert.ok(page().includes(question), page());
  assert.ok(!page().includes(msg("telemetry.not_yet")));
  assert.deepEqual(puts, [], "nothing changes before the answer");
  await click(msg("telemetry.confirm_send"));
  assert.deepEqual([puts, saved], [["minimal"], ["minimal"]]);
  assert.ok(page().includes(question), "the row says where the data goes");

  broken = true;
  await pick(msg("telemetry.off"));
  assert.ok(page().includes(msg("telemetry.save_failed")), page());
  assert.ok(page().includes(question), "a failed change does not look like off");
  assert.deepEqual(saved, ["minimal"]);
  broken = false;
  await pick(msg("telemetry.off"));
  assert.equal(level, "off");
  assert.ok(page().includes(msg("telemetry.hint_off")));
  await act(() => root.unmount());
});

void test("a receiver that cannot be read is an error with a retry, and not the claim that nothing is sent", async () => {
  answer = () => ({ status: 400 });
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await act(() => root.render(<TelemetryRow level="off" onChange={() => {}} />));
  assert.ok(page().includes(msg("telemetry.load_failed")), page());
  assert.ok(!page().includes(msg("telemetry.hint_off")));
  answer = () => ({ body: { receiver: null, level: "off" } });
  await click(msg("telemetry.retry"));
  assert.ok(page().includes(msg("telemetry.hint_off")), page());
  await act(() => root.unmount());
});
