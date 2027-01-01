/*
 * Mounts ChatModeControl in jsdom: its tap, its wrap-around and its live region.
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
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ChatModeControl } = await import("./ChatModeControl");
const { availableChatModes, CHAT_MODE_DESCRIPTION, CHAT_MODE_LABEL } = await import("@/shared/lib/chat-mode");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

after(() => dom.window.close());

void test("a tap moves to the next of the four modes and announces it", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picks: string[] = [];
  const view = (mode: "supervised" | "auto_accept_edits" | "full_access") => (
    <LocaleProvider initialLocale="en">
      <TooltipProvider>
        <ChatModeControl mode={mode} onChange={(m) => picks.push(m)} />
      </TooltipProvider>
    </LocaleProvider>
  );
  await React.act(async () => root.render(view("supervised")));

  const trigger = container.querySelector("button")!;
  assert.equal(trigger.getAttribute("aria-label"), "Permissions: Supervised");
  const live = container.querySelector('[aria-live="polite"]');
  assert.ok(live, container.innerHTML);
  assert.equal(live.textContent, "");

  await React.act(async () => trigger.click());
  assert.deepEqual(picks, ["auto_accept_edits"]);
  await React.act(async () => root.render(view("auto_accept_edits")));
  assert.equal(
    container.querySelector('[aria-live="polite"]')?.textContent,
    CHAT_MODE_LABEL.auto_accept_edits(),
  );
  assert.equal(
    container.querySelector("button")?.getAttribute("aria-label"),
    "Permissions: Auto-accept edits",
  );

  // Full access wraps back to the strictest mode.
  await React.act(async () => root.render(view("full_access")));
  await React.act(async () => container.querySelector("button")!.click());
  assert.deepEqual(picks, ["auto_accept_edits", "supervised"]);

  await React.act(async () => root.unmount());
  container.remove();
});

void test("a tap skips the modes that the CLI does not have", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picks: string[] = [];
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <ChatModeControl
            mode="supervised"
            modes={["supervised", "full_access"]}
            onChange={(m) => picks.push(m)}
          />
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  await React.act(async () => container.querySelector("button")!.click());
  assert.deepEqual(picks, ["full_access"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a tap skips Auto while it is not on offer, and reaches it again when it is", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picks: string[] = [];
  const view = (autoReview: boolean) => (
    <LocaleProvider initialLocale="en">
      <TooltipProvider>
        <ChatModeControl
          mode="auto_accept_edits"
          onChange={(m) => picks.push(m)}
          modes={availableChatModes(autoReview)}
        />
      </TooltipProvider>
    </LocaleProvider>
  );
  await React.act(async () => root.render(view(false)));
  const trigger = container.querySelector("button")!;
  await React.act(async () => trigger.focus());
  const listed = () => document.body.textContent ?? "";
  assert.ok(listed().includes(CHAT_MODE_DESCRIPTION.full_access()), "the tooltip is open");
  assert.ok(!listed().includes(CHAT_MODE_DESCRIPTION.auto()), "the tooltip does not list Auto");
  await React.act(async () => trigger.click());
  assert.deepEqual(picks, ["full_access"]);

  await React.act(async () => root.render(view(true)));
  await React.act(async () => trigger.click());
  assert.deepEqual(picks, ["full_access", "auto"]);

  await React.act(async () => root.unmount());
  container.remove();
});

void test("a tap skips a mode that a setting turned off, and the list gives the reason", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picks: string[] = [];
  let opened = 0;
  const view = (mode: "auto_accept_edits" | "auto") => (
    <LocaleProvider initialLocale="en">
      <TooltipProvider>
        <ChatModeControl
          mode={mode}
          onChange={(m) => picks.push(m)}
          limits={{ auto: "project-settings" }}
          onOpen={() => (opened += 1)}
        />
      </TooltipProvider>
    </LocaleProvider>
  );
  await React.act(async () => root.render(view("auto_accept_edits")));
  const trigger = container.querySelector("button")!;
  await React.act(async () => trigger.focus());
  assert.equal(opened, 1);
  assert.ok(document.body.textContent?.includes("This project's Claude settings turn this mode off."));
  await React.act(async () => trigger.click());
  // A chat that is in the mode can leave it.
  await React.act(async () => root.render(view("auto")));
  await React.act(async () => trigger.click());
  assert.deepEqual(picks, ["full_access", "full_access"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Cmd/Ctrl+Shift+A moves to the next mode once, and not from the terminal", async () => {
  const container = document.createElement("div");
  const terminal = document.createElement("div");
  terminal.className = "xterm";
  document.body.append(container, terminal);
  const root = createRoot(container);
  const picks: string[] = [];
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <ChatModeControl mode="supervised" onChange={(m) => picks.push(m)} />
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  const press = (target: HTMLElement, more = {}) =>
    React.act(async () => {
      const init = { key: "A", code: "KeyA", metaKey: true, shiftKey: true, bubbles: true, cancelable: true };
      target.dispatchEvent(new KeyboardEvent("keydown", { ...init, ...more }));
    });
  await press(document.body);
  await press(document.body, { repeat: true });
  await press(document.body, { shiftKey: false });
  await press(terminal);
  assert.deepEqual(picks, ["auto_accept_edits"]);
  await React.act(async () => root.unmount());
  container.remove();
  terminal.remove();
});
