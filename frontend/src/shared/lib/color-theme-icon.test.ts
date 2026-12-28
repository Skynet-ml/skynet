import { afterEach, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";
import { applyResolvedColorTheme, watchTabIcon } from "./color-theme.ts";

const METADATA_ICON = '<link rel="icon" href="/favicon.png?v=10">';
let dom: JSDOM;

beforeEach(() => {
  dom = new JSDOM(`<!doctype html><html><head>${METADATA_ICON}</head><body></body></html>`);
  Object.assign(globalThis, {
    document: dom.window.document,
    MutationObserver: dom.window.MutationObserver,
  });
});
afterEach(() => dom.window.close());

const icons = () =>
  [...dom.window.document.querySelectorAll('link[rel="icon"]')].map((el) =>
    el.getAttribute("href"),
  );

test("the tab icon follows the painted theme with one link of its own", () => {
  applyResolvedColorTheme("dark");
  assert.deepEqual(icons(), ["/favicon.png?v=10", "/favicon-dark.png?v=10"]);
  applyResolvedColorTheme("light");
  assert.deepEqual(icons(), ["/favicon.png?v=10", "/favicon.png?v=10"]);
});

test("the theme's icon stays last when a page change adds the metadata icon again", async () => {
  applyResolvedColorTheme("dark");
  const stop = watchTabIcon();
  const change = async () => {
    dom.window.document.head.insertAdjacentHTML("beforeend", METADATA_ICON);
    await new Promise((resolve) => setImmediate(resolve));
    return icons().at(-1);
  };
  assert.equal(await change(), "/favicon-dark.png?v=10");
  stop();
  assert.equal(await change(), "/favicon.png?v=10");
});
