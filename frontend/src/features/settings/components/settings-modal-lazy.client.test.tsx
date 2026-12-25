/*
 * Mounts the settings loader: who downloads the settings dialog, and when.
 * settings-modal-lazy.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
let idle: (() => void) | null = null;
Object.assign(dom.window, {
  requestIdleCallback: (callback: () => void) => {
    idle = callback;
    return 1;
  },
  cancelIdleCallback: () => {
    idle = null;
  },
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  localStorage: dom.window.localStorage,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.defineProperty(dom.window.document, "readyState", { value: "complete" });

// Drawing a dynamic() component starts its download, so a mark in its place shows the download.
const require = createRequire(import.meta.url);
// test-preload.cjs can point this import at its bundle, so patch the file that jiti loads.
const alias = JSON.parse(process.env.JITI_ALIAS ?? "{}") as Record<string, string>;
const dynamicFile = require.resolve(alias["next/dynamic"] ?? "next/dynamic");
require(dynamicFile);
const dynamic = require.cache[dynamicFile]!;
dynamic.exports = Object.assign(() => () => <i data-dialog />, { __esModule: true });
dynamic.exports.default = dynamic.exports;

const { createRoot } = await import("react-dom/client");
const { SessionContext } = await import("next-auth/react");
const { SettingsModalProvider, useSettingsActions } = await import("../hooks/use-settings-modal");
const { SettingsModal } = await import("./SettingsModal.lazy");
const { act } = React;

type Status = "authenticated" | "unauthenticated";
let openSettings: () => void = () => {};
function Opener() {
  const { openTo } = useSettingsActions();
  React.useEffect(() => {
    openSettings = () => openTo("billing");
  });
  return null;
}

const container = document.createElement("div");
document.body.append(container);
let root: ReturnType<typeof createRoot>;
const draw = (status: Status) =>
  act(() =>
    root.render(
      <SessionContext.Provider value={{ status, data: null, update: async () => null } as never}>
        <SettingsModalProvider>
          <Opener />
          <SettingsModal />
        </SettingsModalProvider>
      </SessionContext.Provider>,
    ),
  );
const downloads = () => container.querySelector("[data-dialog]") !== null;

beforeEach(() => {
  idle = null;
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  dom.window.history.replaceState(null, "", "/");
});

void test("a signed-out page never downloads the dialog on its own", () => {
  draw("unauthenticated");
  assert.equal(idle, null);
  assert.equal(downloads(), false);
});

void test("a signed-in page downloads the dialog when it goes idle", () => {
  draw("authenticated");
  assert.equal(downloads(), false);
  act(() => idle!());
  assert.equal(downloads(), true);
});

void test("a sign-in with no page load starts the download", () => {
  draw("unauthenticated");
  draw("authenticated");
  act(() => idle!());
  assert.equal(downloads(), true);
});

for (const status of ["authenticated", "unauthenticated"] as const) {
  void test(`opening Settings does not wait for idle (${status})`, () => {
    draw(status);
    act(() => openSettings());
    assert.equal(downloads(), true);
  });

  void test(`a settings link opens at once (${status})`, () => {
    dom.window.history.replaceState(null, "", "/?settings=billing");
    draw(status);
    assert.equal(downloads(), true);
  });
}
