/*
 * Mounts ChatContextUsage in jsdom and checks the ring and its popover.
 * chat-context-usage.render.test.ts runs this file through jiti inside
 * `npm run test:unit`; this file also runs chat-context-popover.client.test.tsx.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ContextReport } from "@/shared/ui/agent/context-usage";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
// Radix measures the popover's trigger; jsdom has no ResizeObserver.
class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}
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
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  ResizeObserver: NoResize,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.assign(dom.window, { ResizeObserver: NoResize, PointerEvent: dom.window.MouseEvent });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ChatContextUsage } = await import("./ChatContextUsage");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
// The popover's own tests share this jsdom.
await import("./chat-context-popover.client.test");

after(() => dom.window.close());

const report = (over: Partial<ContextReport> = {}): ContextReport => ({
  usedTokens: 84_400,
  contextWindow: 200_000,
  autoCompactThreshold: 167_000,
  bufferTokens: 33_000,
  rows: [
    { id: "system_prompt", tokens: 3_000 },
    { id: "builtin_tools", tokens: 12_000 },
    { id: "messages", tokens: 69_400 },
  ],
  inputTokens: 84_000,
  cachedInputTokens: 80_000,
  outputTokens: 400,
  costUsd: 0.12,
  ...over,
});

/** Mount the ring with `usage`; returns the container and a cleanup. */
async function mount(usage: ContextReport | null) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ChatContextUsage usage={usage} />
      </TooltipProvider>,
    ),
  );
  return {
    container,
    cleanup: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("without a report the ring renders nothing: no estimate", async () => {
  const { container, cleanup } = await mount(null);
  assert.equal(container.querySelector("button"), null);
  await cleanup();
});

void test("the ring shows the report's percent, and a click opens the popover with the same numbers", async () => {
  const { container, cleanup } = await mount(report());
  const ring = container.querySelector("button")!;
  assert.equal(ring.getAttribute("aria-label"), "Context usage: 42%");
  await React.act(async () => {
    ring.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true, button: 0 }));
    ring.click();
  });
  const popover = document.querySelector("[data-testid=context-popover]");
  assert.ok(popover, "the popover opens");
  assert.equal(
    popover.closest("[role=dialog]")?.getAttribute("aria-label"),
    "Context window",
    "the popover has an accessible name",
  );
  assert.equal(popover.querySelector("[data-testid=context-percent]")?.textContent, "42%");
  assert.equal(
    popover.querySelector("[data-testid=context-total]")?.textContent,
    "84.4K of 200K tokens used",
  );
  const rows = [...popover.querySelectorAll("[data-testid=context-row]")].map((r) =>
    r.getAttribute("data-row"),
  );
  assert.deepEqual(rows, [
    "messages",
    "builtin_tools",
    "system_prompt",
    "autocompact_buffer",
    "free_space",
  ]);
  await cleanup();
});

void test("Tab loops through the popover in both directions, with a path list closed and open", async () => {
  const { container, cleanup } = await mount(
    report({
      rows: [
        { id: "messages", tokens: 69_400, items: [{ name: "user", tokens: 69_400 }] },
        { id: "memory_files", tokens: 15_000, items: [{ name: "docs/AGENTS.md", tokens: 15_000 }] },
      ],
    }),
  );
  await React.act(async () => container.querySelector("button")!.click());
  const popover = document.querySelector("[data-testid=context-popover]")!;
  const [first, last] = popover.querySelectorAll("button");
  const path = popover.querySelector<HTMLElement>("[data-testid=context-path]")!;
  const tabFrom = async (from: HTMLElement, shiftKey: boolean) => {
    await React.act(async () => {
      from.focus();
      from.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true }),
      );
    });
    return document.activeElement;
  };
  assert.equal(await tabFrom(first!, true), last, "closed: back from the first row");
  assert.equal(await tabFrom(last!, false), first, "closed: on from the last row");
  await React.act(async () => last!.click());
  assert.equal(await tabFrom(first!, true), path, "open: back from the first row");
  assert.equal(await tabFrom(path, false), first, "open: on from the path");
  await cleanup();
});

void test("a report with no counts gives an empty ring that opens the empty state", async () => {
  const nothing = { usedTokens: null, contextWindow: null, rows: undefined };
  const { container, cleanup } = await mount(
    report({ ...nothing, inputTokens: null, cachedInputTokens: null, outputTokens: null, costUsd: null }),
  );
  const ring = container.querySelector("button")!;
  assert.equal(ring.getAttribute("aria-label"), "Context window");
  await React.act(async () => ring.click());
  assert.ok(document.querySelector("[data-testid=context-empty]"));
  await cleanup();
});

void test("an unknown window shows tokens with no percent", async () => {
  const { container, cleanup } = await mount(
    report({ contextWindow: null, autoCompactThreshold: null }),
  );
  assert.equal(
    container.querySelector("button")?.getAttribute("aria-label"),
    "Context usage: 84,400 tokens",
  );
  await cleanup();
});

void test("the popover closes when the report goes away, and does not reopen when a report comes back", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (usage: ContextReport | null) =>
    React.act(async () =>
      root.render(
        <TooltipProvider>
          <ChatContextUsage usage={usage} />
        </TooltipProvider>,
      ),
    );
  await show(report());
  const ring = container.querySelector("button")!;
  await React.act(async () => {
    ring.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true, button: 0 }));
    ring.click();
  });
  assert.ok(document.querySelector("[data-testid=context-popover]"), "the popover opens");
  await show(null);
  assert.equal(document.querySelector("[data-testid=context-popover]"), null);
  await show(report({ usedTokens: 90_000 }));
  assert.ok(container.querySelector("button"), "the ring is back");
  assert.equal(
    document.querySelector("[data-testid=context-popover]"),
    null,
    "the popover stays closed",
  );
  await React.act(async () => root.unmount());
  container.remove();
});
