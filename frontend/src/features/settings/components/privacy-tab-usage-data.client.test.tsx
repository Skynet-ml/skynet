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
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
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
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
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

/** Each request that is not a read, and each read of a path that names the usage data. */
const sent: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  if ((init?.method ?? "GET") !== "GET" || /telemetry|usage/.test(url.pathname)) sent.push(url.href);
  return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;
Object.defineProperty(dom.window.navigator, "sendBeacon", {
  value: (url: string) => sent.push(url),
});

// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) {
      return { format: "module", source: "export {};", shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { msg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { parseDevicePrefs, readDevicePrefs } = await import("@/shared/lib/device-prefs");
const { DEVICE_PREFS_KEY } = await import("@/shared/lib/device-prefs-script");
const { PrivacyTab } = await import("./PrivacyTab");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
const key = (target: Element, name: string) =>
  target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));
const page = () => document.body.textContent ?? "";
const button = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=option], [role=radio], [role=menuitemradio]")].filter(
    (found) => found.textContent?.trim() === text,
  );
const saved = () => parseDevicePrefs(localStorage.getItem(DEVICE_PREFS_KEY)).localUsageData;

void test("the usage data is off, a higher level asks first and says that nothing is sent, and nothing goes out", async () => {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <SessionProvider session={null} refetchOnWindowFocus={false}>
        <TooltipProvider>
          <PrivacyTab />
        </TooltipProvider>
      </SessionProvider>,
    ),
  );
  assert.match(page(), new RegExp(msg("telemetry.label")));
  assert.match(page(), new RegExp(msg("settings.privacy.analytics.label")), "the old row stays");
  assert.ok(page().includes(msg("telemetry.hint_off")));
  assert.equal(readDevicePrefs().localUsageData, "off");
  const pick = async (level: string) => {
    const trigger = document.querySelector<HTMLElement>(
      `[role="combobox"][aria-label="${msg("telemetry.label")}"]`,
    )!;
    trigger.focus();
    await act(() => key(trigger, "Enter"));
    const [option] = button(level);
    assert.ok(option, page());
    await act(() => key(option, "Enter"));
  };
  await pick(msg("telemetry.minimal"));
  assert.ok(page().includes(msg("telemetry.confirm_title")), page());
  assert.ok(page().includes(msg("telemetry.not_yet" as never)), "the question says that nothing is sent");
  assert.equal(saved(), "off", "nothing changes before the answer");
  await act(() => button(msg("telemetry.cancel"))[0]!.click());
  assert.equal(saved(), "off");

  await pick(msg("telemetry.minimal"));
  await act(() => button(msg("telemetry.confirm")).at(-1)!.click());
  assert.equal(saved(), "minimal", "the switch is saved");
  assert.deepEqual(sent, [], "no request and no beacon carries usage data");

  await pick(msg("telemetry.off"));
  assert.equal(saved(), "off", "a lower level needs no question");
  assert.deepEqual(sent, []);
  await act(() => root.unmount());
});
