/*
 * node --test cannot load .tsx, so use-chats-on-expand.render.test.ts runs
 * this through jiti inside `npm run test:unit`. The harness wires the real
 * collapse, mode and expand hooks as Sidebar does.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { createRoot } = await import("react-dom/client");
const { requestSidebarToggle } = await import("@/shared/lib/sidebar-toggle");
const { useSidebarCollapsed } = await import("./use-sidebar-collapsed");
const { SIDEBAR_MODE_STORAGE_KEY, useSidebarMode } = await import("../lib/use-sidebar-mode");
const { useChatsOnExpand } = await import("./use-chats-on-expand");

after(() => dom.window.close());

const noop = () => {};

/** Render the rail's state on `pathname` and show it as data attributes. */
function Harness({ pathname }: { pathname: string }) {
  const [mode, setMode] = useSidebarMode(true);
  const { isCollapsed } = useSidebarCollapsed(true, noop);
  useChatsOnExpand(isCollapsed, pathname, true, setMode);
  return <div data-mode={String(mode)} data-collapsed={String(isCollapsed)} />;
}

/** Mount on `pathname` with Optimizations saved, collapse, then expand. */
async function collapseThenExpand(pathname: string): Promise<string | undefined> {
  window.localStorage.clear();
  window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, "optimizations");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const el = () => container.firstElementChild as HTMLElement;
  try {
    await React.act(async () => root.render(<Harness pathname={pathname} />));
    assert.equal(el().dataset.mode, "optimizations");
    await React.act(async () => requestSidebarToggle());
    assert.equal(el().dataset.collapsed, "true");
    assert.equal(el().dataset.mode, "optimizations");
    await React.act(async () => requestSidebarToggle());
    assert.equal(el().dataset.collapsed, "false");
    return el().dataset.mode;
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
}

void test("an expand on /chat opens the Chats view", async () => {
  assert.equal(await collapseThenExpand("/chat"), "chats");
  assert.equal(window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY), "chats");
});

void test("an expand on another page keeps the saved Optimizations view", async () => {
  assert.equal(await collapseThenExpand("/dashboard"), "optimizations");
  assert.equal(window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY), "optimizations");
});

void test("the first render on /chat does not count as an expand", async () => {
  window.localStorage.clear();
  window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, "optimizations");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () => root.render(<Harness pathname="/chat" />));
    assert.equal((container.firstElementChild as HTMLElement).dataset.mode, "optimizations");
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
});
