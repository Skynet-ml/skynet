/* Settings > Chat on a mounted page. chat-tab.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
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
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  KeyboardEvent: dom.window.KeyboardEvent,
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

const engine = { on: true, policy: null as unknown, fails: false, reads: 0, puts: [] as string[] };
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (path.includes("keep-awake")) {
    engine.puts.push(String(init?.body));
    return Response.json({ on: false });
  }
  if (path.endsWith("/managedPolicy/get")) {
    engine.reads += 1;
    return engine.fails
      ? Response.json({ detail: { code: "unavailable" } }, { status: 503 })
      : Response.json({ result: engine.policy });
  }
  if (path.includes("/local/")) return Response.json({ on: engine.on, ready: engine.on, state: engine.on ? "ready" : "off" });
  throw new Error(`unexpected request ${path}`);
}) as typeof fetch;

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { DEFAULT_DEVICE_PREFS, readDevicePrefs, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { ManagedRow } = await import("./ManagedRow");
const { isLocked } = await import("../lib/policy-store");

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});
after(() => dom.window.close());

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <>
        <ManagedRow paths={["promptSuggestionsEnabled"]}>
          <button type="button" aria-label="locked" />
        </ManagedRow>
        <ManagedRow paths={["telemetryTier"]}>
          <button type="button" aria-label="free" />
        </ManagedRow>
      </>,
    ),
  );
  await React.act(() => new Promise<void>((r) => setTimeout(r, 50)));
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}

void test("a locked row is off, names the organization and shows the value of the organization", async () => {
  setDevicePrefs({ suggestions: true });
  engine.policy = {
    organization: "Example Org",
    supportUrl: "https://help.example.test",
    lockedSettings: ["promptSuggestionsEnabled", "keepAwakeWhileAgentsWork"],
    values: { promptSuggestionsEnabled: false, keepAwakeWhileAgentsWork: false },
  };
  const view = await mount();
  const sets = view.querySelectorAll("fieldset");
  assert.equal(sets.length, 1);
  assert.equal(sets[0]!.disabled, true);
  assert.ok(sets[0]!.querySelector("[aria-label=locked]"));
  assert.match(view.textContent, /Example Org/);
  assert.equal(view.querySelector("a")?.getAttribute("href"), "https://help.example.test");
  assert.equal(readDevicePrefs().suggestions, false);
  assert.equal(engine.puts.length, 1);
});

void test("a help page that is no web address is no link", async () => {
  engine.policy = { organization: "Example Org", supportUrl: "javascript:alert(1)", lockedSettings: ["promptSuggestionsEnabled"], values: {} };
  const view = await mount();
  assert.match(view.textContent, /Example Org/);
  assert.equal(view.querySelector("a"), null);
});

void test("without a policy the rows stay as they are", async () => {
  engine.policy = null;
  assert.equal((await mount()).querySelector("fieldset"), null);
});

void test("a lock covers its own path, the paths below it and the paths above it", () => {
  assert.equal(isLocked(["mcpServers.docs"], "mcpServers"), true);
  assert.equal(isLocked(["mcpServers"], "mcpServers.docs"), true);
  assert.equal(isLocked(["mcpServers"], "mcpServersOther"), false);
});
