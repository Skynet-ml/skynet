/*
 * Mounts the installed app's rows and quit hint in jsdom, with a fake of the app's bridge.
 * desktop-behaviour.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { QuitHint as Hint } from "../bridge";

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
const { ToastContainer } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DesktopBehaviourRows } = await import("./DesktopBehaviourRows");
const { QuitNoticeHost } = await import("./QuitNoticeHost");
const { DEFAULT_DESKTOP_SETTINGS } = await import("../types");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
const page = () => document.body.textContent ?? "";
const key = (target: Element, name: string) =>
  target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));

/** A fake of the app's main process. */
function fakeApp() {
  const app = {
    saved: { ...DEFAULT_DESKTOP_SETTINGS },
    saves: [] as unknown[],
    failRead: false,
    failSave: false,
    hint: (_: Hint) => {},
  };
  Object.assign(window, {
    skynetDesktop: {
      behaviour: {
        get: async () => {
          if (app.failRead) throw new Error("raw read error");
          return { ...app.saved };
        },
        save: async (change: object) => {
          app.saves.push(change);
          if (app.failSave) throw new Error("raw save error");
          Object.assign(app.saved, change);
        },
        onQuitHint: (listener: (hint: Hint) => void) => {
          app.hint = listener;
          return () => (app.hint = () => {});
        },
      },
    },
  });
  return app;
}

let unmount = async () => {};
async function mount(element: React.ReactNode) {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <TooltipProvider>
        {element}
        <ToastContainer />
      </TooltipProvider>,
    ),
  );
  unmount = async () => {
    await act(() => root.unmount());
    container.remove();
  };
  return container;
}
afterEach(async () => {
  await unmount();
  unmount = async () => {};
  Reflect.deleteProperty(window, "skynetDesktop");
});
const control = (label: string) => {
  const found = [
    ...document.querySelectorAll<HTMLElement>('[role="switch"], [role="combobox"]'),
  ].find(
    (each) =>
      each.getAttribute("aria-label") === label ||
      document.getElementById(each.getAttribute("aria-labelledby") ?? "")?.textContent === label,
  );
  assert.ok(found, document.body.innerHTML);
  return found;
};
const isOn = (label: string) => control(label).getAttribute("aria-checked") === "true";

void test("the rows show the app's saved choices, and a change reaches the app", async () => {
  const app = fakeApp();
  app.saved.stayInMenuBar = true;
  await mount(<DesktopBehaviourRows />);
  assert.equal(isOn(msg("desktop_behaviour.menu_bar")), true);
  assert.equal(isOn(msg("desktop_behaviour.ask_delete")), true);
  await act(() => control(msg("desktop_behaviour.ask_delete")).click());
  assert.equal(isOn(msg("desktop_behaviour.ask_delete")), false);
  const quit = control(msg("desktop_behaviour.quit"));
  quit.focus();
  await act(() => key(quit, "Enter"));
  const twice = [...document.querySelectorAll('[role="option"]')].find(
    (option) => option.textContent === msg("desktop_behaviour.quit_double-click"),
  );
  assert.ok(twice, page());
  await act(() => key(twice, "Enter"));
  assert.deepEqual(app.saves, [{ askBeforeDelete: false }, { quitShortcut: "double-click" }]);
});

void test("the questions before archive and unpin are off until the user turns them on", async () => {
  const app = fakeApp();
  await mount(<DesktopBehaviourRows />);
  for (const name of ["desktop_behaviour.ask_archive", "desktop_behaviour.ask_unpin"] as const) {
    assert.equal(isOn(msg(name)), false);
    await act(() => control(msg(name)).click());
    assert.equal(isOn(msg(name)), true);
  }
  assert.deepEqual(app.saves, [{ askBeforeArchive: true }, { askBeforeUnpin: true }]);
});

void test("a save that fails puts the old choice back and shows no raw error", async () => {
  const app = fakeApp();
  app.failSave = true;
  await mount(<DesktopBehaviourRows />);
  await act(() => control(msg("desktop_behaviour.badge")).click());
  assert.equal(isOn(msg("desktop_behaviour.badge")), true);
  assert.ok(page().includes(msg("settings.upkeep.save_failed")), page());
  assert.doesNotMatch(page(), /raw save error/);
});

void test("choices that cannot be read show an error, and Retry reads them again", async () => {
  const app = fakeApp();
  app.failRead = true;
  await mount(<DesktopBehaviourRows />);
  assert.ok(page().includes(msg("cli_settings.load_failed")), page());
  assert.doesNotMatch(page(), /raw read error/);
  app.failRead = false;
  const retry = [...document.querySelectorAll("button")].find(
    (each) => each.textContent === msg("settings.model_privacy.retry"),
  );
  await act(() => retry!.click());
  assert.equal(isOn(msg("desktop_behaviour.badge")), true);
});

void test("without the app there are no rows and no quit hint", async () => {
  const container = await mount(
    <>
      <DesktopBehaviourRows />
      <QuitNoticeHost />
    </>,
  );
  assert.equal(container.textContent, "");
});

void test("the quit hint shows while the keys are down, and a short hold leaves time to read it", async () => {
  const app = fakeApp();
  const container = await mount(<QuitNoticeHost />);
  assert.equal(container.textContent, "");
  await act(() => app.hint({ state: "down", mode: "hold" }));
  assert.match(container.textContent ?? "", /Hold .*Q.* or press it twice to quit/);
  await act(() => app.hint({ state: "up" }));
  assert.match(container.textContent ?? "", /press it twice/, "it stays for a short time");
  // act shows an update only at its end, so the timer and the fade each need their own wait.
  for (const wait of [1300, 400])
    await React.act(async () => {
      await new Promise((done) => setTimeout(done, wait));
    });
  assert.equal(container.textContent, "");
});
