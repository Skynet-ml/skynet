/*
 * Mounts a message while its Markdown code loads, in jsdom.
 * lazy-message-markdown.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html dir='rtl'><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  ResizeObserver: class {
    observe() {}
    disconnect() {}
  },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, { matchMedia: globalThis.matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { UserBubble } = await import("./user-bubble");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

after(() => dom.window.close());

void test("the raw text shows until the Markdown code is loaded, and a later message has no raw step", async () => {
  const mount = () => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    // Not awaited: the first commit is what the reader sees while the code loads.
    void React.act(() =>
      root.render(
        <LocaleProvider initialLocale="en">
          <UserBubble content="Use **two** labels" />
        </LocaleProvider>,
      ),
    );
    return { bubble: () => container.querySelector("[data-user-message-bubble]")!, root };
  };
  const first = mount();
  assert.match(first.bubble().textContent ?? "", /Use \*\*two\*\* labels/);
  assert.equal(first.bubble().querySelector("strong"), null);
  for (let i = 0; i < 400 && !first.bubble().querySelector("strong"); i++) {
    await React.act(() => new Promise((resolve) => setTimeout(resolve, 25)));
  }
  assert.equal(first.bubble().querySelector("strong")?.textContent, "two");

  const second = mount();
  assert.equal(second.bubble().querySelector("strong")?.textContent, "two");
  // The tail follows the page, so only the text inside the bubble sets a direction.
  assert.equal(second.bubble().hasAttribute("dir"), false);
  await React.act(async () => {
    first.root.unmount();
    second.root.unmount();
  });
});
