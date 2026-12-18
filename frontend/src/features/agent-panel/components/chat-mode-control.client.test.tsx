/*
 * Mounts ChatModeControl in jsdom: its menu, its pick and its live region.
 * chat-mode-control.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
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
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ChatModeControl } = await import("./ChatModeControl");
const { CHAT_MODE_LABEL } = await import("@/shared/lib/chat-mode");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

after(() => dom.window.close());

const ITEMS = '[role="menuitemradio"]';

void test("the menu lists the four T3 modes, checks the current one, and a pick reports and announces it", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picks: string[] = [];
  const view = (mode: "supervised" | "full_access") => (
    <LocaleProvider initialLocale="en">
      <ChatModeControl mode={mode} onChange={(m) => picks.push(m)} />
    </LocaleProvider>
  );
  await React.act(async () => root.render(view("supervised")));

  const trigger = container.querySelector("button")!;
  assert.equal(trigger.getAttribute("aria-label"), "Permissions: Supervised");
  const live = container.querySelector('[aria-live="polite"]');
  assert.ok(live, container.innerHTML);
  assert.equal(live.textContent, "");

  await React.act(async () => {
    trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  const items = [...document.querySelectorAll<HTMLElement>(ITEMS)];
  assert.deepEqual(
    items.map((i) => i.querySelector("span > span")?.textContent),
    ["Supervised", "Auto-accept edits", "Auto", "Full access"],
  );
  assert.deepEqual(
    items.map((i) => i.getAttribute("aria-checked")),
    ["true", "false", "false", "false"],
  );
  assert.match(items[3]!.textContent ?? "", /without prompts/);

  await React.act(async () => items[3]!.click());
  assert.deepEqual(picks, ["full_access"]);
  await React.act(async () => root.render(view("full_access")));
  assert.equal(container.querySelector('[aria-live="polite"]')?.textContent, CHAT_MODE_LABEL.full_access());
  assert.equal(container.querySelector("button")?.getAttribute("aria-label"), "Permissions: Full access");

  await React.act(async () => root.unmount());
  container.remove();
});
