/*
 * The stored shape of the Explore results.
 * ExploreView.render.test.ts runs this file through jiti.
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

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { layoutHint } = await import("@/shared/lib/layout-hint");
const { ExploreView } = await import("./ExploreView");
const { exploreLayoutKey } = await import("./ResultsSkeleton");

const session = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
};
let found = 0;
globalThis.fetch = async (input) => {
  const url = String(input);
  if (url.includes("/api/auth/session")) return Response.json(session);
  if (url.includes("search"))
    return Response.json({
      results: Array.from({ length: found }, (_, i) => ({
        optimization_id: `run-${i}`,
        task_name: `Run ${i}`,
        created_at: "2026-01-01T00:00:00Z",
      })),
      total: 21,
      search_type: null,
      queries: [],
    });
  return Response.json({ detail: "none" }, { status: 404 });
};
after(() => dom.window.close());

/** Show Explore at a URL whose answer has `rows` rows, then leave it. */
async function visit(params: string, rows: number) {
  found = rows;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const router = { push() {}, replace() {}, prefetch() {} };
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <AppRouterContext.Provider value={router as never}>
              <PathnameContext.Provider value="/explore">
                <SearchParamsContext.Provider value={new URLSearchParams(params) as never}>
                  <ExploreView />
                </SearchParamsContext.Provider>
              </PathnameContext.Provider>
            </AppRouterContext.Provider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  await React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 50))));
  assert.equal(container.querySelectorAll("#explore-results > li").length, rows);
  await React.act(async () => root.unmount());
}

const remembered = () => layoutHint<{ rows: unknown[] }>(exploreLayoutKey("mine"))?.rows.length;

void test("only page 1 without filters sets the bones of the next visit", async () => {
  await visit("corpus=mine", 5);
  assert.equal(remembered(), 5);
  await visit("corpus=mine&page=3", 1);
  assert.equal(remembered(), 5);
  await visit("corpus=mine&q=word", 2);
  assert.equal(remembered(), 5);
  await visit("corpus=mine&sort=oldest", 2);
  assert.equal(remembered(), 5);
  await visit("corpus=mine", 4);
  assert.equal(remembered(), 4);
});

void test("another corpus sets its own bones, not those of a plain visit", async () => {
  const plain = () => layoutHint<{ rows: unknown[] }>(exploreLayoutKey("last"))?.rows.length;
  await visit("corpus=mine", 5);
  assert.equal(plain(), 5);
  await visit("corpus=public", 2);
  assert.equal(plain(), 5);
  assert.equal(layoutHint<{ rows: unknown[] }>(exploreLayoutKey("public"))?.rows.length, 2);
});
