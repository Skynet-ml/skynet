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

// Each read of the account's theme waits here until the test answers it.
const reads: Array<(theme: unknown) => void> = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const path = new URL(String(input)).pathname;
  if (!path.endsWith("/account/app-theme")) throw new Error(`unexpected request ${path}`);
  return new Promise<Response>((done) => {
    reads.push((theme) =>
      done(
        new Response(JSON.stringify({ custom_theme: theme }), {
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
  });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { SessionContext } = await import("next-auth/react");
const { LocaleProvider, ThemeProvider, useColorTheme } = await import("@/shared/providers");
const { HOSTED_LINK_CHANGED_EVENT } = await import("@/shared/lib/api");
const { COLOR_THEMES } = await import("@/shared/lib/color-theme");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { CUSTOM_THEME_STORAGE_KEY } = await import("@/shared/lib/custom-theme");
after(() => dom.window.close());

const named = (label: string) => ({
  label,
  contrast: "normal",
  light: { "--background": "#ffffff" },
  dark: { "--background": "#101010" },
});
const stored = () => dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY);

/** Mount the provider; `label` is the theme on screen, `set` is setCustomTheme. */
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  let current: ReturnType<typeof useColorTheme>;
  function Probe() {
    current = useColorTheme();
    return null;
  }
  const show = (status: "authenticated" | "unauthenticated" | "loading") =>
    React.act(async () =>
      root.render(
        <SessionContext.Provider value={{ status, data: null, update: async () => null } as never}>
          <LocaleProvider initialLocale="en">
            <ThemeProvider>
              <Probe />
            </ThemeProvider>
          </LocaleProvider>
        </SessionContext.Provider>,
      ),
    );
  return {
    show,
    theme: () => current.theme,
    label: () => current.customTheme?.label ?? null,
    set: (theme: unknown) => React.act(async () => current.setCustomTheme(theme as never)),
    answer: (index: number, theme: unknown) => React.act(async () => reads[index]!(theme)),
    async unmount() {
      await React.act(async () => root.unmount());
      container.remove();
      reads.length = 0;
      dom.window.localStorage.clear();
    },
  };
}

void test("a slow first read does not overwrite a newer theme", async () => {
  const app = await mount();
  try {
    await app.show("authenticated");
    await app.set(named("New"));
    await app.answer(0, named("Old"));
    assert.equal(app.label(), "New");
    assert.match(stored() ?? "", /New/);
  } finally {
    await app.unmount();
  }
});

void test("a slow first read does not overwrite a theme from another tab", async () => {
  const app = await mount();
  try {
    await app.show("authenticated");
    dom.window.localStorage.setItem(CUSTOM_THEME_STORAGE_KEY, JSON.stringify(named("Other tab")));
    await React.act(async () => {
      dom.window.dispatchEvent(
        new dom.window.StorageEvent("storage", { key: CUSTOM_THEME_STORAGE_KEY }),
      );
    });
    await app.answer(0, named("Old"));
    assert.equal(app.label(), "Other tab");
  } finally {
    await app.unmount();
  }
});

void test("a link change reads the theme again, and only the newest read counts", async () => {
  const app = await mount();
  try {
    await app.show("authenticated");
    await React.act(async () => {
      dom.window.dispatchEvent(new dom.window.Event(HOSTED_LINK_CHANGED_EVENT));
    });
    assert.equal(reads.length, 2);
    await app.answer(1, named("Linked"));
    await app.answer(0, named("Local"));
    assert.equal(app.label(), "Linked");
  } finally {
    await app.unmount();
  }
});

void test("sign-out removes the theme from the screen and the cache", async () => {
  const app = await mount();
  try {
    await app.show("authenticated");
    await app.answer(0, named("Mine"));
    assert.match(stored() ?? "", /Mine/);
    await app.show("loading");
    assert.equal(app.label(), "Mine", "a session that still loads keeps the early paint");
    await app.show("unauthenticated");
    assert.equal(app.label(), null);
    assert.equal(stored(), null);
  } finally {
    await app.unmount();
  }
});

void test("the user's key steps through the appearances", async () => {
  const app = await mount();
  const press = () =>
    React.act(async () => {
      window.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "a", code: "KeyA", altKey: true, bubbles: true }),
      );
    });
  try {
    await app.show("loading");
    await press();
    assert.equal(app.theme(), "system", "no rule, no key");
    setKeyRules([{ command: "appearance.cycle", key: "alt+a" }]);
    const seen = [];
    for (let step = 0; step < COLOR_THEMES.length; step++) {
      await press();
      seen.push(app.theme());
    }
    assert.deepEqual(seen, [...COLOR_THEMES.slice(1), COLOR_THEMES[0]]);
  } finally {
    setKeyRules(null);
    await app.unmount();
  }
});
