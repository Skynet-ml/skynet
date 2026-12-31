/*
 * Mounts the background service row in jsdom, with a fake of the app's bridge and of the local server.
 * background-service.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ServiceState } from "../types";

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
const { BackgroundService } = await import("./BackgroundService");
after(() => dom.window.close());

const act = (run: () => void, wait = 20) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, wait));
  });
const page = () => document.body.textContent ?? "";
const RUNNING: ServiceState = { status: "running", version: "1.2.3" };

/** A fake of the app's main process, and the chats that the local server gives. */
function fakeApp(state: ServiceState | null) {
  const app = { state, next: RUNNING as ServiceState | null, acts: [] as string[], fail: false };
  Object.assign(window, {
    skynetDesktop: {
      backgroundService: {
        state: async () => {
          if (app.fail) throw new Error("raw read error");
          return app.state;
        },
        act: async (action: string) => {
          app.acts.push(action);
          if (app.fail) throw new Error("raw save error");
          return (app.state = app.next);
        },
      },
    },
  });
  return app;
}
let chats: Array<{ id: string; activity: string }> = [];
globalThis.fetch = (async (input: RequestInfo | URL) =>
  String(input).includes("/agent/conversations")
    ? Response.json(chats)
    : new Response("{}", { status: 404 })) as typeof fetch;

let unmount = async () => {};
async function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <TooltipProvider>
        <BackgroundService />
        <ToastContainer />
      </TooltipProvider>,
    ),
  );
  unmount = async () => {
    await act(() => root.unmount());
    container.remove();
  };
}
afterEach(async () => {
  await unmount();
  unmount = async () => {};
  chats = [];
  Reflect.deleteProperty(window, "skynetDesktop");
});
const toggle = () => document.querySelector<HTMLElement>('[role="switch"]');
const button = (label: string) =>
  [...document.querySelectorAll<HTMLElement>("button")].filter(
    (each) => each.getAttribute("aria-label") === label || each.textContent === label,
  );

void test("there is no row on the web, before the first answer says so, or where the app cannot have a service", async () => {
  await mount();
  assert.equal(toggle(), null);
  await unmount();
  fakeApp({ status: "unavailable", reason: "unsupported" });
  await mount();
  assert.equal(toggle(), null);
  assert.equal(page().includes(msg("background_service.label")), false);
});

void test("it is off until the user turns it on, and off again asks nothing", async () => {
  const app = fakeApp({ status: "off" });
  chats = [{ id: "a", activity: "working" }];
  await mount();
  assert.equal(toggle()!.getAttribute("aria-checked"), "false");
  await act(() => toggle()!.click());
  assert.deepEqual(app.acts, ["install"]);
  assert.equal(toggle()!.getAttribute("aria-checked"), "true");
  assert.ok(page().includes("1.2.3"));
  app.next = { status: "off" };
  await act(() => toggle()!.click());
  assert.deepEqual(app.acts, ["install", "remove"]);
  assert.equal(toggle()!.getAttribute("aria-checked"), "false");
});

void test("a restart asks first only while a chat works", async () => {
  const app = fakeApp(RUNNING);
  const label = msg("background_service.app_restart");
  chats = [
    { id: "a", activity: "working" },
    { id: "b", activity: "waiting" },
  ];
  await mount();
  await act(() => button(label)[0]!.click());
  assert.deepEqual(app.acts, []);
  assert.ok(page().includes(msg("background_service.app_restart_title")));
  await act(() => button(label).at(-1)!.click());
  assert.deepEqual(app.acts, ["restart"]);
  chats = [];
  await act(() => void window.dispatchEvent(new Event("skynet:conversations-changed")), 600);
  await act(() => button(label)[0]!.click());
  assert.deepEqual(app.acts, ["restart", "restart"]);
});

void test("a login item for an old place of the app offers a repair", async () => {
  const app = fakeApp({ status: "broken", logPath: "/logs/background-service.log" });
  await mount();
  assert.ok(page().includes("/logs/background-service.log"));
  await act(() => button(msg("background_service.repair"))[0]!.click());
  assert.deepEqual(app.acts, ["repair"]);
  assert.ok(page().includes(msg("background_service.running")));
});

void test("a change that fails says so and shows the real state, and a failed read can be tried again", async () => {
  const app = fakeApp({ status: "off" });
  await mount();
  app.next = null;
  app.state = { status: "off" };
  await act(() => toggle()!.click());
  assert.ok(page().includes(msg("settings.upkeep.save_failed")));
  app.fail = true;
  app.state = { status: "off" };
  await act(() => toggle()?.click());
  assert.ok(page().includes(msg("background_service.failed")));
  assert.equal(page().includes("raw"), false);
  app.fail = false;
  await act(() => button(msg("background_service.retry"))[0]!.click());
  assert.equal(toggle()!.getAttribute("aria-checked"), "false");
});
