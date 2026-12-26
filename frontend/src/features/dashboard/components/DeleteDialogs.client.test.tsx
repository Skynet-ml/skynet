/*
 * Closes the bulk delete dialog in jsdom. DeleteDialogs.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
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
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  HTMLInputElement: dom.window.HTMLInputElement,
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
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

// Keep the exit animation open, as a browser does.
const computed = dom.window.getComputedStyle.bind(dom.window);
globalThis.getComputedStyle = ((el: Element) =>
  new Proxy(computed(el), {
    get: (style, key) =>
      key === "animationName"
        ? el.getAttribute("data-state") === "closed"
          ? "exit"
          : "enter"
        : Reflect.get(style, key),
  })) as typeof getComputedStyle;

const { createRoot } = await import("react-dom/client");
const { DeleteDialogs } = await import("./DeleteDialogs");

after(() => dom.window.close());

void test("the dialog keeps its count while it closes", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (open: boolean, count: number) =>
    React.act(async () =>
      root.render(
        <DeleteDialogs
          bulkDeleteOpen={open}
          setBulkDeleteOpen={() => {}}
          bulkDeleting={false}
          confirmBulkDelete={() => {}}
          selectedCount={count}
        />,
      ),
    );
  const text = () => document.querySelector('[role="dialog"]')?.textContent ?? "";
  await show(false, 1);
  await show(true, 3);
  const open = text();
  assert.match(open, /3/);
  await show(false, 0);
  assert.equal(document.querySelector('[role="dialog"]')?.getAttribute("data-state"), "closed");
  assert.equal(text(), open);
  await React.act(async () => root.unmount());
  container.remove();
});
