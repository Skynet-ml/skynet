/*
 * Mounts the docs table of contents and the docs search in jsdom.
 * docs-navigation.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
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
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  DOMRect: dom.window.DOMRect,
  // The media tiles and the viewer need these.
  MutationObserver: dom.window.MutationObserver,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
// The panel's icon and card libraries read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
});
const scrolled: Array<{ id: string; block: unknown }> = [];
dom.window.HTMLElement.prototype.scrollIntoView = function (this: HTMLElement, options) {
  scrolled.push({ id: this.id, block: (options as ScrollIntoViewOptions)?.block });
};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

globalThis.fetch = (async () =>
  Response.json(
    ["One", "Two", "Three"].map((title) => ({
      href: `/docs/${title}`,
      title,
      section: "Start",
      headings: [],
      text: title,
    })),
  )) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DOCS_CHROME } = await import("../lib/chrome");
const { DocsSearch } = await import("./docs-search");
const { DocsToc } = await import("./docs-toc");
const { DocsHistory } = await import("./docs-history");

after(() => dom.window.close());

const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await flush();
  return { container, unmount: () => React.act(async () => root.unmount()) };
}

void test("the table of contents marks the last section at the end of the page", async () => {
  const tops: Record<string, number> = { a: 100, b: 400, c: 700 };
  const headings = Object.entries(tops).map(([id, top]) => {
    const el = document.createElement("h2");
    el.id = id;
    el.getBoundingClientRect = () => ({ top: top - window.scrollY }) as DOMRect;
    document.body.append(el);
    return { depth: 2 as const, text: id, id };
  });
  // The page can scroll 300px, so only "b" can reach the 120px line.
  Object.defineProperty(document.documentElement, "scrollHeight", {
    configurable: true,
    value: window.innerHeight + 300,
  });
  const view = await mount(<DocsToc headings={headings} title="On this page" />);
  const current = () => view.container.querySelector("[aria-current]")?.textContent;
  const scrollTo = async (y: number) => {
    Object.assign(window, { scrollY: y });
    await React.act(async () => window.dispatchEvent(new Event("scroll")));
  };
  try {
    assert.equal(current(), "a");
    await scrollTo(290);
    assert.equal(current(), "b");
    await scrollTo(300);
    assert.equal(current(), "c");
    await scrollTo(0);
    assert.equal(current(), "a");
  } finally {
    await view.unmount();
    headings.forEach((h) => document.getElementById(h.id)?.remove());
  }
});

void test("a clicked section stays marked at the end of the page until the user scrolls", async () => {
  // The page can scroll 300px: "a" reaches the top, "b" and "c" do not.
  const tops: Record<string, number> = { a: 100, b: 500, c: 700 };
  const headings = Object.entries(tops).map(([id, top]) => {
    const el = document.createElement("h2");
    el.id = id;
    el.getBoundingClientRect = () => ({ top: top - window.scrollY }) as DOMRect;
    document.body.append(el);
    return { depth: 2 as const, text: id, id };
  });
  Object.defineProperty(document.documentElement, "scrollHeight", {
    configurable: true,
    value: window.innerHeight + 300,
  });
  Object.assign(window, { scrollY: 0 });
  const view = await mount(<DocsToc headings={headings} title="On this page" />);
  const current = () => view.container.querySelector("[aria-current]")?.textContent;
  const click = (id: string) =>
    React.act(async () => view.container.querySelector<HTMLElement>(`a[href="#${id}"]`)?.click());
  const scrollTo = async (y: number) => {
    Object.assign(window, { scrollY: y });
    await React.act(async () => window.dispatchEvent(new Event("scroll")));
  };
  try {
    await click("b");
    await scrollTo(150);
    await scrollTo(300);
    assert.equal(current(), "b");
    // No scroll follows a click at the end of the page.
    await click("c");
    assert.equal(current(), "c");
    await click("b");
    assert.equal(current(), "b");
    await scrollTo(250);
    await scrollTo(300);
    assert.equal(current(), "c");
    // A click that opens a new tab does not pick a section on this page.
    for (const key of ["ctrlKey", "metaKey", "shiftKey", "altKey"]) {
      await scrollTo(0);
      await React.act(async () =>
        view.container
          .querySelector('a[href="#b"]')
          ?.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, [key]: true })),
      );
      await scrollTo(300);
      assert.equal(current(), "c", key);
    }
    await click("a");
    await scrollTo(20);
    assert.equal(current(), "a");
    await scrollTo(300);
    assert.equal(current(), "c");
  } finally {
    await view.unmount();
    headings.forEach((h) => document.getElementById(h.id)?.remove());
  }
});

const search = (locale: string) => (
  <AppRouterContext.Provider value={{ push() {} } as never}>
    <LocaleProvider initialLocale="en">
      <UserPrefsProvider>
        <TooltipProvider>
          <DocsSearch locale={locale} dir="ltr" labels={DOCS_CHROME.en} />
        </TooltipProvider>
      </UserPrefsProvider>
    </LocaleProvider>
  </AppRouterContext.Provider>
);

void test("Back to a section of another page renders that page", async () => {
  const replaced: string[] = [];
  const router = { replace: (href: string) => replaced.push(href) };
  const view = await mount(
    <AppRouterContext.Provider value={router as never}>
      <PathnameContext.Provider value="/docs/concepts/engines">
        <DocsHistory />
      </PathnameContext.Provider>
    </AppRouterContext.Provider>,
  );
  const start = window.location.href;
  const pop = async (href: string, state: unknown) => {
    window.history.replaceState(state, "", href);
    await React.act(async () => window.dispatchEvent(new dom.window.PopStateEvent("popstate", { state })));
  };
  try {
    // The router renders its own entries, and a section of this page needs no render.
    await pop("/docs", { __NA: true });
    await pop("/docs/concepts/engines#top", null);
    assert.deepEqual(replaced, []);
    await pop("/docs#one-product", null);
    assert.deepEqual(replaced, ["/docs#one-product"]);
  } finally {
    await view.unmount();
    window.history.replaceState(null, "", start);
  }
});

void test("the arrow keys and a new query scroll the search list, the mouse does not", async () => {
  const view = await mount(search("en"));
  try {
    await React.act(async () => view.container.querySelector("button")?.click());
    await flush();
    const input = document.getElementById("docs-search-input");
    assert.ok(input);
    scrolled.length = 0;
    await React.act(async () =>
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })),
    );
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-1");
    assert.deepEqual(scrolled, [{ id: "docs-search-1", block: "nearest" }]);
    const mouse = (type: string) =>
      React.act(async () =>
        document
          .getElementById("docs-search-2")
          ?.dispatchEvent(new MouseEvent(type, { bubbles: true })),
      );
    // A scroll under a still pointer sends mouseover (React's mouse enter) without mousemove.
    await mouse("mouseover");
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-1");
    await mouse("mousemove");
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-2");
    assert.equal(scrolled.length, 1);

    // jsdom has no layout, so the test sets the scroll position that the keys leave.
    const list = document.getElementById("docs-search-results");
    assert.ok(list);
    const press = (key: string) =>
      React.act(async () =>
        input.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true })),
      );
    const type = (value: string) =>
      React.act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });

    // The keys wrap from the last row to the first, which shows the top of the list.
    list.scrollTop = 90;
    await press("ArrowDown");
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-0");
    assert.equal(list.scrollTop, 0);
    await press("ArrowUp");
    assert.equal(scrolled.at(-1)?.id, "docs-search-2");

    // A strong match, no match, and no query select the first row, which shows the top.
    const before = scrolled.length;
    for (const value of ["Two", "zzz", ""]) {
      list.scrollTop = 90;
      await type(value);
      assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-0", value);
      assert.equal(list.scrollTop, 0, value);
    }
    assert.equal(scrolled.length, before);

    // Weak matches select the Ask row at the end. Enter acts on it, so each new query shows it.
    for (const [n, value] of ["Two thing", "Two things"].entries()) {
      await type(value);
      assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-1", value);
      assert.deepEqual(scrolled.slice(before + n), [{ id: "docs-search-1", block: "nearest" }]);
    }
  } finally {
    await view.unmount();
  }
});

void test("a search index that loads late brings the selected row into view", async () => {
  const load = globalThis.fetch;
  let release = () => {};
  const loaded = new Promise<void>((resolve) => (release = resolve));
  globalThis.fetch = async (...args) => {
    await loaded;
    return load(...args);
  };
  // Another locale, because the index of each locale loads once.
  const view = await mount(search("he"));
  try {
    await React.act(async () => view.container.querySelector("button")?.click());
    await flush();
    const input = document.getElementById("docs-search-input");
    assert.ok(input);
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(
        input,
        "Two thing",
      );
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-0");
    scrolled.length = 0;
    release();
    await flush();
    assert.equal(input.getAttribute("aria-activedescendant"), "docs-search-1");
    assert.deepEqual(scrolled, [{ id: "docs-search-1", block: "nearest" }]);
  } finally {
    globalThis.fetch = load;
    await view.unmount();
  }
});
