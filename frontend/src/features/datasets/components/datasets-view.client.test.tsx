/*
 * The search bar of the datasets page keeps its height on a narrow screen.
 * datasets-view.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/datasets",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  // An open channel would keep the test process alive.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (() => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
})) as never;
globalThis.matchMedia = dom.window.matchMedia;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider } = await import("@/features/settings");
const { DatasetsView } = await import("./DatasetsView");

const session = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
};
const dataset = {
  id: "a",
  name: "First",
  role: "owner",
  row_count: 1,
  column_count: 1,
  byte_size: 10,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};
globalThis.fetch = async (input) => {
  const url = String(input);
  if (url.includes("/api/auth/session")) return Response.json(session);
  if (url.includes("/datasets/library")) return Response.json({ datasets: [dataset] });
  return Response.json({});
};
after(() => dom.window.close());

void test("the search bar grows only in the row layout, so the column layout keeps its height", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <AppRouterContext.Provider value={{ push() {}, replace() {} } as never}>
              <SearchParamsContext.Provider value={new URLSearchParams() as never}>
                <SettingsModalProvider>
                  <DatasetsView />
                </SettingsModalProvider>
              </SearchParamsContext.Provider>
            </AppRouterContext.Provider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  await React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));

  const bar = container.querySelector("[data-search-bar]");
  const row = bar?.parentElement;
  // Before the checks: a mounted view keeps the process alive after a failure.
  await React.act(async () => root.unmount());
  assert.ok(bar, "the search bar shows");
  assert.ok(row?.classList.contains("flex-col"));
  // In a column, flex-1 sets the height to 0 and lets the bar shrink.
  assert.equal(bar.classList.contains("flex-1"), false);
  assert.equal(bar.classList.contains("shrink-0"), true);
  assert.equal(bar.classList.contains("sm:flex-1"), true);
});
