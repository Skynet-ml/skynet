import assert from "node:assert/strict";
import { registerHooks } from "node:module";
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
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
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
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({ load(url, context, nextLoad) {
  if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
  return nextLoad(url, context);
} });
const { createRoot } = await import("react-dom/client");
const { CodeModeSetting } = await import("./CodeModeSetting");
const { UserPrefsProvider } = await import("../hooks/use-user-prefs");
const { readPref } = await import("../lib/prefs");
after(() => dom.window.close());

void test("the first switch on asks once; a cancel leaves code mode off", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<UserPrefsProvider><CodeModeSetting /></UserPrefsProvider>));
  const toggle = () =>
    React.act(async () => container.querySelector<HTMLElement>('button[role="switch"]')!.click());
  const dialog = () => document.querySelector('[role="dialog"], [role="alertdialog"]');
  const answer = (name: string) =>
    React.act(async () => {
      const button = [...dialog()!.querySelectorAll("button")].find((b) => b.textContent === name);
      assert.ok(button, dialog()!.innerHTML);
      button.click();
    });
  try {
    await toggle();
    assert.match(dialog()!.textContent!, /Turn on code mode\?/);
    assert.equal(readPref("agentCodeMode"), false);
    await answer("Cancel");
    assert.equal(readPref("agentCodeMode"), false);

    await toggle();
    await answer("Turn on");
    assert.equal(readPref("agentCodeMode"), true);

    await toggle();
    assert.equal(readPref("agentCodeMode"), false, "off needs no answer");
    await toggle();
    assert.equal(readPref("agentCodeMode"), true, "the second time needs no answer");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
