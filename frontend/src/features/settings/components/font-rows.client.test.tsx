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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  localStorage: dom.window.localStorage,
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
const env = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;

// The other parts of the tab need the backend; without it they show nothing.
globalThis.fetch = (async () => new Response("{}", { status: 500 })) as typeof fetch;
Object.assign(dom.window.HTMLElement.prototype, {
  scrollIntoView() {},
  hasPointerCapture: () => false,
});
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DEFAULT_DEVICE_PREFS, readDevicePrefs, setDevicePrefs } = await import(
  "@/shared/lib/device-prefs"
);
const { msg } = await import("@/shared/lib/messages");
const { InterfaceFonts } = await import("./InterfaceFonts");
const { CodeTab } = await import("./CodeTab");
after(() => dom.window.close());

type Key = Parameters<typeof msg>[0];
const named = (key: string) =>
  document.querySelector<HTMLElement>(`[aria-label="${msg(key as Key)}"]`);
const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 10)));

let unmount = async () => {};
async function mount(node: React.ReactElement) {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>{node}</TooltipProvider>
      </LocaleProvider>,
    ),
  );
  await settle();
}
afterEach(async () => {
  await unmount();
  env.localMode = true;
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
  Reflect.deleteProperty(window, "queryLocalFonts");
});

async function pick(key: string, label: string) {
  await React.act(async () => {
    named(key)!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
  const options = [...document.querySelectorAll<HTMLElement>('[role="option"]')];
  const option = options.find((node) => node.textContent === label);
  assert.ok(option, `${label} in ${options.map((node) => node.textContent).join(", ")}`);
  await React.act(async () => {
    option.focus();
    option.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
}

async function size(key: string, value: string) {
  const input = named(key) as HTMLInputElement;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await React.act(async () => input.dispatchEvent(new Event("focusout", { bubbles: true })));
}

void test("the interface and the message box take their own font and size at once", async () => {
  await mount(<InterfaceFonts />);
  const root = document.documentElement;
  await pick("settings.fonts.interface", "Georgia");
  await size("settings.fonts.interface.size", "18");
  await size("settings.fonts.prompt.size", "20");
  assert.equal(root.style.getPropertyValue("--own-ui-font"), '"Georgia"');
  assert.equal(root.style.fontSize, "18px");
  assert.equal(root.style.getPropertyValue("--own-prompt-size"), "20px");
  await pick("settings.fonts.interface", msg("settings.code.font.default"));
  assert.equal(root.hasAttribute("data-own-ui-font"), false);
});

void test("the menu lists the fonts of this device when the browser names them", async () => {
  Object.assign(window, {
    queryLocalFonts: async () =>
      [".Hidden", "Zapfino", "Zapfino", "Bad;Name", "Baskerville"].map((family) => ({ family })),
  });
  await mount(<InterfaceFonts />);
  await pick("settings.fonts.prompt", "Baskerville");
  assert.equal(readDevicePrefs().promptFont, "Baskerville");
  await pick("settings.fonts.prompt", "Zapfino");
  assert.equal(readDevicePrefs().promptFont, "Zapfino");
});

void test("the terminal has its own font, and the code size again means that it follows the code", async () => {
  await mount(<CodeTab />);
  await pick("settings.terminal.font", "Menlo");
  await size("settings.terminal.size", "17");
  assert.deepEqual([readDevicePrefs().terminalFont, readDevicePrefs().terminalSize], ["Menlo", 17]);
  await size("settings.terminal.size", "14");
  assert.equal(readDevicePrefs().terminalSize, 0);
});

void test("the web app has none of these rows", async () => {
  env.localMode = false;
  await mount(
    <>
      <InterfaceFonts />
      <CodeTab />
    </>,
  );
  for (const key of ["settings.fonts.interface", "settings.fonts.prompt", "settings.terminal.font"])
    assert.equal(named(key), null, key);
});
