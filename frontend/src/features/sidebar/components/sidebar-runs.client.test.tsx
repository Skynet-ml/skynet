/*
 * Mounts the sidebar with its run list, and checks the wait of the next page.
 * sidebar-runs.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/dashboard",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLAnchorElement: dom.window.HTMLAnchorElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  // A right-click menu places itself at a DOMRect of the pointer.
  DOMRect: dom.window.DOMRect,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  // The poppers of the dropdown menus and the tooltips measure size.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
dom.window.matchMedia = globalThis.matchMedia;
const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { BalanceProvider } = await import("@/features/billing");
const { SettingsModalProvider } = await import("@/features/settings");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { Sidebar } = await import("./Sidebar");

after(() => dom.window.close());

const session = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
};
const run = (n: number) => ({
  optimization_id: `run-${n}`,
  name: `Run ${n}`,
  status: "success",
  created_at: "2026-01-01T00:00:00Z",
});
// Both run lists ask for their next page at the same time.
const waiting: Array<(response: Response) => void> = [];
globalThis.fetch = async (input) => {
  const url = new URL(String(input), "https://example.test/");
  if (url.pathname.includes("/api/auth/session")) return Response.json(session);
  if (url.pathname.includes("/optimizations")) {
    if (url.searchParams.get("offset") !== "0" && url.searchParams.has("offset"))
      return new Promise<Response>((resolve) => waiting.push(resolve));
    const items = Array.from({ length: 20 }, (_, n) => run(n));
    return Response.json({ items, total: 60 });
  }
  return Response.json({ detail: "none" }, { status: 404 });
};
// The end of the list comes on screen when a test says so.
let reachEnd: () => void = () => {};
Object.assign(globalThis, {
  IntersectionObserver: class {
    constructor(callback: (entries: Array<{ isIntersecting: boolean }>) => void) {
      reachEnd = () => callback([{ isIntersecting: true }]);
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});

const settle = () =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));

void test("a slow next page shows its progress, and only a page that lands teaches its time", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval"] });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <BalanceProvider>
              <SettingsModalProvider>
                <Sidebar />
              </SettingsModalProvider>
            </BalanceProvider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  const nextPage = async (response: Response) => {
    await React.act(async () => reachEnd());
    await React.act(async () => {
      now += 3000;
      t.mock.timers.tick(3000);
    });
    assert.equal(container.querySelectorAll('[role="progressbar"]').length, 1);
    await React.act(async () => {
      for (const answer of waiting.splice(0)) answer(response.clone());
    });
    await settle();
    assert.equal(container.querySelectorAll('[role="progressbar"]').length, 0);
  };
  try {
    await settle();
    assert.ok(container.textContent?.includes("Run 1"));
    await nextPage(Response.json({ detail: "down" }, { status: 400 }));
    assert.equal(expectedWait("sidebar-runs-more"), null);
    await nextPage(Response.json({ items: [run(20)], total: 60 }));
    assert.equal(expectedWait("sidebar-runs-more"), 3000);
  } finally {
    await React.act(async () => root.unmount());
  }
});
