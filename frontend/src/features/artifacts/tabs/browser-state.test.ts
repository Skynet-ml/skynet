import assert from "node:assert/strict";
import { test } from "node:test";

import {
  addressText,
  boundsOf,
  EMPTY_BROWSER,
  pageLabel,
  parseBrowserState,
  sameBounds,
  splitAddress,
  tabShortcut,
} from "./browser-state.ts";

test("the desktop state is read and malformed parts are dropped", () => {
  assert.deepEqual(parseBrowserState(null), EMPTY_BROWSER);
  assert.deepEqual(parseBrowserState("x"), EMPTY_BROWSER);
  const state = parseBrowserState({
    tabs: [
      { tabId: "tab_1", url: "https://a.test/", title: "A", active: true, loading: false },
      { tabId: "", url: "https://b.test/" },
      { url: "https://c.test/" },
      null,
      { tabId: "tab_2", url: 5, title: null, active: "yes" },
    ],
    canGoBack: true,
    canGoForward: "no",
  });
  assert.deepEqual(state, {
    tabs: [
      {
        tabId: "tab_1",
        url: "https://a.test/",
        title: "A",
        icon: null,
        active: true,
        loading: false,
        agent: false,
        addressed: false,
        zoom: null,
      },
      {
        tabId: "tab_2",
        url: "",
        title: "",
        icon: null,
        active: false,
        loading: false,
        agent: false,
        addressed: false,
        zoom: null,
      },
    ],
    canGoBack: true,
    canGoForward: false,
    driving: null,
    typeIn: null,
  });
});

test("the page that waits for an address is read, and an older desktop app names none", () => {
  const tabs = [{ tabId: "tab_1", url: "about:blank" }];
  const typeIn = (raw: unknown) => parseBrowserState({ tabs, typeIn: raw }).typeIn;
  assert.deepEqual(typeIn({ tabId: "tab_1", turn: 2, more: 1 }), { tabId: "tab_1", turn: 2 });
  assert.equal(parseBrowserState({ tabs }).typeIn, null);
  for (const raw of [null, "tab_1", { tabId: "tab_1" }, { tabId: "tab_9", turn: 1 }]) {
    assert.equal(typeIn(raw), null);
  }
});

test("the find request and its count are read only for a page that exists", () => {
  const tabs = [{ tabId: "tab_1", url: "https://a.test/" }];
  const state = parseBrowserState({
    tabs,
    findIn: { tabId: "tab_1", turn: 3 },
    found: { at: 1, count: 4 },
  });
  assert.deepEqual(state.findIn, { tabId: "tab_1", turn: 3 });
  assert.deepEqual(state.found, { at: 1, count: 4 });
  const bad = parseBrowserState({ tabs, findIn: { tabId: "tab_9", turn: 3 }, found: { at: "1" } });
  assert.equal(bad.findIn, undefined);
  assert.equal(bad.found, undefined);
});

test("the agent's pages and the page it drives are read", () => {
  const tabs = [
    { tabId: "tab_1", url: "https://a.test/", agent: true, addressed: true },
    { tabId: "tab_2", url: "https://b.test/", agent: "yes", addressed: "yes" },
  ];
  const state = parseBrowserState({ tabs, driving: "tab_1" });
  assert.deepEqual(
    state.tabs.map((t) => t.agent),
    [true, false],
  );
  assert.equal(state.driving, "tab_1");
  // A driven page that is gone is not shown as driven.
  assert.equal(parseBrowserState({ tabs, driving: "tab_9" }).driving, null);
  assert.equal(parseBrowserState({ tabs, driving: 3 }).driving, null);
});

test("the zoom of a page is a number, else the page has none", () => {
  const zooms = [1.25, "2", Number.NaN, undefined];
  const tabs = zooms.map((zoom, i) => ({ tabId: `tab_${i}`, url: "https://a.test/", zoom }));
  assert.deepEqual(
    parseBrowserState({ tabs }).tabs.map((t) => t.zoom),
    [1.25, null, null, null],
  );
});

test("an address splits into the host and the rest, like Chrome shows it", () => {
  assert.deepEqual(splitAddress("https://docs.test/a/b?q=1#h"), {
    host: "docs.test",
    rest: "/a/b?q=1#h",
  });
  assert.deepEqual(splitAddress("http://x.test:8080/"), { host: "x.test:8080", rest: "" });
  assert.equal(splitAddress("about:blank"), null);
  assert.equal(splitAddress("file:///etc/hosts"), null);
  assert.equal(splitAddress("not a url"), null);
});

test("a site icon is read only as small image data", () => {
  const read = (icon: unknown) =>
    parseBrowserState({ tabs: [{ tabId: "t", url: "https://a.test/", icon }] }).tabs[0]?.icon;
  for (const icon of ["data:image/png;base64,iVBORw0KGgo=", "data:image/x-icon;base64,AAABAA=="])
    assert.equal(read(icon), icon);
  for (const icon of [
    undefined,
    5,
    "",
    "https://a.test/favicon.ico",
    "data:text/html;base64,AAAA",
    "data:image/svg+xml;base64,PHN2Zy8+",
    "data:image/jpeg;base64,/9j/",
    'data:image/png;base64,AA"A',
    `data:image/png;base64,${"A".repeat(200_000)}`,
  ])
    assert.equal(read(icon), null);
});

test("a page label falls back from the title to the host and the address", () => {
  const page = {
    tabId: "t",
    url: "https://example.test/a",
    title: "  ",
    icon: null,
    active: true,
    loading: false,
    agent: false,
  };
  assert.equal(pageLabel({ ...page, title: " Docs " }), "Docs");
  assert.equal(pageLabel(page), "example.test");
  assert.equal(pageLabel({ ...page, title: "about:blank" }), "example.test");
  assert.equal(pageLabel({ ...page, url: "about:blank", title: "about:blank" }), "");
  assert.equal(pageLabel({ ...page, url: "about:blank" }), "");
  assert.equal(pageLabel({ ...page, url: "" }), "");
  assert.equal(addressText("about:blank"), "");
  assert.equal(addressText("https://x.test/"), "https://x.test/");
});

test("the page box becomes whole-pixel bounds, or null when hidden", () => {
  assert.deepEqual(boundsOf({ left: 10.4, top: 20.6, width: 300.9, height: 200.2 }), {
    x: 10,
    y: 21,
    width: 300,
    height: 200,
  });
  assert.equal(boundsOf({ left: 0, top: 0, width: 0, height: 100 }), null);
  assert.equal(boundsOf({ left: 0, top: 0, width: 100, height: 0.5 }), null);
  const a = { x: 1, y: 2, width: 3, height: 4 };
  assert.ok(sameBounds(a, { ...a }));
  assert.ok(!sameBounds(a, { ...a, x: 2 }));
  assert.ok(sameBounds(null, null));
  assert.ok(!sameBounds(a, null));
});

test("Chrome's tab keys map to commands", () => {
  const key = (k: string, more: Partial<Parameters<typeof tabShortcut>[0]> = {}) =>
    tabShortcut({ key: k, primary: true, ctrlKey: false, shiftKey: false, altKey: false, ...more });
  assert.deepEqual(key("t"), { type: "new" });
  assert.deepEqual(key("T", { shiftKey: true }), { type: "reopen" });
  assert.deepEqual(key("w"), { type: "close" });
  assert.deepEqual(key("3"), { type: "select-index", index: 3 });
  assert.deepEqual(key("Tab", { primary: false, ctrlKey: true }), { type: "select-step", step: 1 });
  assert.deepEqual(key("Tab", { primary: false, ctrlKey: true, shiftKey: true }), {
    type: "select-step",
    step: -1,
  });
  assert.deepEqual(key("0"), { type: "zoom-step", step: 0 });
  assert.deepEqual(key("f"), { type: "ask-find" });
  assert.equal(key("t", { primary: false }), null);
  assert.equal(key("t", { altKey: true }), null);
  assert.equal(key("W", { shiftKey: true }), null);
  assert.equal(key("a"), null);
});
