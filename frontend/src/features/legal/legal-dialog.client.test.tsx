import assert from "node:assert/strict";
import { registerHooks } from "node:module";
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
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The browser catalog leaves the legal page text out (SKY-639), so the popup must fetch it.
const catalog = buildActiveCatalog("en");
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = Object.fromEntries(
  Object.entries(catalog).filter(([key]) => !/^legal\.(terms|privacy|chrome)\./.test(key)),
);
(dom.window as unknown as { __APP_LOCALE__: unknown }).__APP_LOCALE__ = "en";
const requests: string[] = [];
// A proxy or login page can answer 200 with HTML instead of the JSON catalog.
globalThis.fetch = (async (input: RequestInfo | URL) => {
  requests.push(String(input));
  return new Response("<!doctype html><title>Sign in</title>", {
    status: 200,
    headers: { "Content-Type": "text/html" },
  });
}) as typeof fetch;
// Node cannot load stylesheets; a CSS module reads as an empty class map.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css"))
      return { format: "module", source: "export default {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LegalDialog } = await import("./LegalDialog");
after(() => dom.window.close());

void test("the popup shows the load error when the legal messages answer is not JSON", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () => root.render(<LegalDialog kind="terms" onClose={() => {}} />));
    // Let the rejected res.json() reach the effect's error handler.
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
    assert.deepEqual(requests, ["/legal-messages?locale=en"]);
    const alert = document.body.querySelector('[role="alert"]');
    assert.ok(alert, "the popup shows an alert");
    assert.equal(alert.textContent, catalog["legal.load_failed"]);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a slow load shows its progress, and only a load that finishes teaches its time", async () => {
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  const real = globalThis.fetch;
  let answer = () => {};
  globalThis.fetch = (() =>
    new Promise<Response>((resolve) => {
      answer = () => resolve(Response.json(catalog));
    })) as typeof fetch;
  let now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (kind: "terms" | null) =>
    React.act(async () => root.render(<LegalDialog kind={kind} onClose={() => {}} />));
  const pass = () =>
    React.act(async () => {
      now += 6000;
      mock.timers.tick(6000);
    });
  const progress = () => document.body.querySelectorAll('[role="progressbar"]').length;
  try {
    await show("terms");
    assert.equal(progress(), 0);
    await pass();
    assert.equal(progress(), 1);
    await show(null);
    assert.equal(expectedWait("legal-messages"), null, "a popup that closes first");
    await show("terms");
    await pass();
    await React.act(async () => {
      answer();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    assert.equal(progress(), 0);
    assert.equal(expectedWait("legal-messages"), 6000);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    mock.timers.reset();
    mock.restoreAll();
    globalThis.fetch = real;
  }
});
