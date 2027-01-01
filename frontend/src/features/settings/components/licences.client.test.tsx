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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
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
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const packages = [
  { name: "T3 Code", version: "", licence: "MIT", text: "The text of T3" },
  { name: "left-pad", version: "1.3.0", licence: "WTFPL", text: "Do what you want" },
  { name: "effect", version: "4.0.0", licence: "MIT", text: "The text of effect" },
];
let answer: [number, unknown] = [200, { packages }];
const requests: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  requests.push(new URL(String(input)).pathname);
  return new Response(JSON.stringify(answer[1]), {
    status: answer[0],
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
// CSS has no behavior in this DOM test.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css"))
      return { format: "module", source: "export default {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { msg } = await import("@/shared/lib/messages");
const { LegalRows } = await import("./LegalRows");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find((node) =>
    (node.getAttribute("aria-label") ?? node.textContent)!.startsWith(label),
  )!;
const click = async (label: string) => {
  await React.act(async () => button(label).click());
  await settle();
};
const dialog = () => document.querySelector('[role="dialog"]')!;
async function opened(run: () => Promise<void>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<LegalRows />));
  try {
    await click(msg("legal.licences.link"));
    await run();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

void test("the row in Settings lists the packages, and each opens its licence", () =>
  opened(async () => {
    assert.deepEqual(requests, ["/local/engine/licences"]);
    assert.equal(dialog().querySelectorAll("li").length, 3);
    assert.match(dialog().textContent!, /3 packages/);
    assert.doesNotMatch(dialog().textContent!, /Do what you want/);
    await click("left-pad");
    assert.equal(dialog().querySelector("pre")!.textContent, "Do what you want");

    const search = dialog().querySelector("input")!;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        search,
        "mit",
      );
      search.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    assert.deepEqual(
      [...dialog().querySelectorAll("li bdi:first-child")].map((node) => node.textContent),
      ["T3 Code", "effect"],
    );
  }));

void test("a build without licence files says so", async () => {
  answer = [200, { packages: null }];
  await opened(async () => assert.ok(dialog().textContent!.includes(msg("legal.licences.missing"))));
});

void test("a failed read can be tried again", async () => {
  answer = [500, {}];
  await opened(async () => {
    assert.ok(dialog().querySelector('[role="alert"]'));
    answer = [200, { packages }];
    await click(msg("settings.retry"));
    assert.equal(dialog().querySelectorAll("li").length, 3);
  });
});
