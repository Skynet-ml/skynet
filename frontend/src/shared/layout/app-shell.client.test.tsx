/*
 * Mounts the app shell in jsdom with stand-ins for its features, to check the keys that the shell
 * itself owns. app-shell.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { SessionProvider } from "next-auth/react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
const { window } = dom;
let device: "desktop" | "phone" = "desktop";
const { document } = window;
Object.assign(window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { localMode: true },
  matchMedia: (query: string) => ({
    matches: query === (device === "phone" ? "(max-width: 767px)" : "(min-width: 768px)"),
    media: query,
    addEventListener() {},
    removeEventListener() {},
  }),
});
// jsdom has no layout, and F6 stops only at what is on the screen.
window.HTMLElement.prototype.getClientRects = () => [{ width: 10, height: 10 }] as never;
Object.assign(globalThis, {
  React,
  window,
  self: window,
  document,
  localStorage: window.localStorage,
  sessionStorage: window.sessionStorage,
  matchMedia: window.matchMedia,
  HTMLElement: window.HTMLElement,
  SVGElement: window.SVGElement,
  Element: window.Element,
  Node: window.Node,
  CustomEvent: window.CustomEvent,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
  // An open channel keeps the test process alive.
  BroadcastChannel: undefined,
  IS_REACT_ACT_ENVIRONMENT: true,
  fetch: () => new Promise(() => {}),
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: window.navigator });

const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { DeviceClassProvider } = await import("@/shared/hooks/use-device-class");
const { SettingsModalProvider } = await import("@/features/settings");
const { AppShell } = await import("./app-shell");

let unmount = async () => {};
afterEach(async () => {
  await unmount();
  setKeyRules(null);
  Reflect.deleteProperty(window, "skynetDesktop");
});

// The animation timers of the window keep the process open.
after(() => window.close());

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  const session = { user: { name: "Dev" }, expires: "2099-01-01T00:00:00.000Z" };
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <SessionProvider session={session as never}>
          <DeviceClassProvider initial={device}>
            <SettingsModalProvider>
              <AppShell>
                <div className="xterm">
                  <textarea aria-label="terminal" onKeyDown={() => taken.push("terminal")} />
                </div>
              </AppShell>
            </SettingsModalProvider>
          </DeviceClassProvider>
        </SessionProvider>
      </LocaleProvider>,
    ),
  );
  for (let i = 0; i < 50 && !container.querySelector("#sidebar-button, nav"); i++)
    await React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  const terminal = container.querySelector("textarea");
  assert.ok(terminal, container.innerHTML);
  await React.act(async () => terminal.focus());
}

/** The keys that reached the terminal. */
const taken: string[] = [];

async function press(key: string, init: KeyboardEventInit = {}) {
  const event = new window.KeyboardEvent("keydown", {
    key,
    code: key,
    bubbles: true,
    cancelable: true,
    ...init,
  });
  await React.act(async () => void document.activeElement!.dispatchEvent(event));
  return event.defaultPrevented;
}
const focused = () =>
  document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.id;

void test("in the desktop app F6 and Shift+F6 go round the areas, also from a terminal", async () => {
  Object.assign(window, { skynetDesktop: {} });
  await mount();
  taken.length = 0;
  assert.equal(await press("F6"), true);
  assert.equal(focused(), "sidebar-button");
  assert.equal(await press("F6"), true);
  assert.equal(focused(), "terminal");
  assert.equal(await press("F6", { shiftKey: true }), true);
  assert.equal(focused(), "sidebar-button");
  await press("F6");
  await press("F6");
  assert.deepEqual(taken, [], "the shell gets no F6");
});

void test("the user's own keys replace F6", async () => {
  Object.assign(window, { skynetDesktop: {} });
  setKeyRules([{ command: "workspace.focusNext", key: "alt+q" }]);
  await mount();
  assert.equal(await press("F6"), false);
  assert.equal(focused(), "terminal");
  assert.equal(await press("q", { code: "KeyQ", altKey: true }), true);
  assert.equal(focused(), "sidebar-button");
});

void test("a browser keeps its own F6", async () => {
  await mount();
  assert.equal(await press("F6"), false);
  assert.equal(focused(), "terminal");
});

void test("a paired phone shows the chats and its settings, and nothing of the owner's account", async () => {
  const env = window as unknown as { __APP_ENV__: object };
  const before = env.__APP_ENV__;
  const links = () => [...document.querySelectorAll("nav a")].map((link) => link.getAttribute("href"));
  device = "phone";
  try {
    await mount();
    assert.ok(document.querySelector("#bell"));
    assert.ok(links().includes("/explore"));
    await unmount();
    env.__APP_ENV__ = { localMode: true, paired: true, apiUrl: "/_api" };
    await mount();
    assert.equal(document.querySelector("#bell"), null);
    assert.deepEqual(links(), ["/chat"]);
    assert.ok(document.querySelector('nav button[aria-label="Settings"]'));
    assert.equal(document.querySelector('nav button[aria-label="Account"]'), null);
  } finally {
    device = "desktop";
    env.__APP_ENV__ = before;
  }
});
