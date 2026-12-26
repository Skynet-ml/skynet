/*
 * Mounts the date picker in jsdom and presses the arrow keys in its month grid.
 * app-date-picker.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// CSS has no behavior in this DOM test.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: {
    apiUrl: "http://localhost:8000",
    appVersion: "1",
    localMode: true,
    hostedAppUrl: "https://app.test",
  },
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// Radix reads many DOM classes as globals.
for (const name of Object.getOwnPropertyNames(dom.window)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, {
    configurable: true,
    get: () => (dom.window as unknown as Record<string, unknown>)[name],
  });
}

const { setClientLocale } = await import("@/shared/lib/runtime-locale");
const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { AppDatePicker } = await import("./app-date-picker");

after(() => dom.window.close());

/** Open the picker on December 15 in one language and return the day after each key. */
async function days(lang: "en" | "he", keys: Array<[string, KeyboardEventInit?]>) {
  setClientLocale(lang);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <AppDatePicker value="2026-12-15" onChange={() => {}} />
      </TooltipProvider>,
    );
    await settle();
  });
  await React.act(async () => {
    container.querySelector("button")!.click();
    await settle();
  });
  const grid = document.querySelector('[role="grid"]')!;
  const day = () => grid.querySelector('button[tabindex="0"]')?.textContent;
  const seen = [day()];
  for (const [key, init] of keys) {
    await React.act(async () => {
      grid.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, ...init }));
      await settle();
    });
    seen.push(day());
    if (!init) assert.equal(document.activeElement?.textContent, day());
  }
  await React.act(async () => root.unmount());
  container.remove();
  return seen;
}

void test("ArrowLeft is the day before in English and the day after in Hebrew", async () => {
  assert.deepEqual(await days("en", [["ArrowLeft"], ["ArrowRight"], ["ArrowRight"]]), [
    "15",
    "14",
    "15",
    "16",
  ]);
  assert.deepEqual(await days("he", [["ArrowLeft"], ["ArrowRight"], ["ArrowRight"]]), [
    "15",
    "16",
    "15",
    "14",
  ]);
});

void test("a browser shortcut such as Alt+Left does not move the day", async () => {
  assert.deepEqual(await days("en", [["ArrowLeft", { altKey: true }]]), ["15", "15"]);
});

void test("the focus stays on the day when a key changes the month", async () => {
  assert.deepEqual(await days("en", [["End"], ["ArrowRight"], ["PageUp"]]), ["15", "31", "1", "1"]);
});
