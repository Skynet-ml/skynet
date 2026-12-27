/*
 * Mounts the sliding menu highlight in jsdom.
 * sliding-highlight.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  MutationObserver: dom.window.MutationObserver,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
// jsdom has no layout: rows stack in DOM order, 48px each.
const rowTop = (row: Element) =>
  [...row.parentElement!.querySelectorAll('[role="option"]')].indexOf(row) * 48;
Object.defineProperty(dom.window.HTMLElement.prototype, "offsetParent", {
  configurable: true,
  get(this: HTMLElement) {
    return this.parentElement;
  },
});
Object.defineProperty(dom.window.HTMLElement.prototype, "offsetTop", {
  configurable: true,
  get(this: HTMLElement) {
    return rowTop(this);
  },
});

const { createRoot } = await import("react-dom/client");
const { SlidingHighlight } = await import("./sliding-highlight");

after(() => dom.window.close());

void test("the fill follows the lit row when a search removes and adds rows", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  // "de" is lit through every step, so no attribute of a row that stays changes.
  const show = (rows: string[]) =>
    React.act(async () =>
      root.render(
        <div>
          <SlidingHighlight />
          {rows.map((row) => (
            <div key={row} role="option" aria-selected={row === "de"}>
              {row}
            </div>
          ))}
        </div>,
      ),
    );
  await show(["ar", "cs", "de", "en"]);
  const fill = container.querySelector<HTMLElement>(".bui-menu-highlight")!;
  const at = () => [fill.style.translate, fill.style.opacity];
  assert.deepEqual(at(), ["0px 96px", "1"]);
  await show(["de", "en"]);
  assert.deepEqual(at(), ["0px 0px", "1"]);
  await show(["ar", "de", "en"]);
  assert.deepEqual(at(), ["0px 48px", "1"]);
  await show([]);
  assert.equal(at()[1], "0");
  await React.act(async () => root.unmount());
  container.remove();
});

void test("the fill takes the new row width when the menu changes size", async () => {
  let resized = () => {};
  let watched: Element | null = null;
  globalThis.ResizeObserver = class {
    constructor(callback: () => void) {
      resized = callback;
    }
    observe(target: Element) {
      watched = target;
    }
    unobserve() {}
    disconnect() {
      watched = null;
    }
  } as unknown as typeof ResizeObserver;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <div>
        <SlidingHighlight />
        <div role="option" aria-selected />
      </div>,
    ),
  );
  const fill = container.querySelector<HTMLElement>(".bui-menu-highlight")!;
  assert.equal(watched, fill.parentElement);
  const row = container.querySelector('[role="option"]')!;
  Object.defineProperty(row, "offsetWidth", { value: 320 });
  resized();
  assert.equal(fill.style.width, "320px");
  await React.act(async () => root.unmount());
  assert.equal(watched, null);
  container.remove();
});
