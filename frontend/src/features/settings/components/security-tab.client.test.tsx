import assert from "node:assert/strict";
import { registerHooks } from "node:module";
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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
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
};

/** Each answer that a test holds back, by the end of its path. */
const held: Record<string, (body: unknown) => void> = {};
const asked: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const { pathname } = new URL(String(input), "https://example.test");
  asked.push(pathname);
  const body = await new Promise((done) => (held[pathname.split("/").at(-1)!] = done));
  return Response.json(body);
}) as typeof fetch;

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
const { msg } = await import("@/shared/lib/messages");
const { layoutHint, rememberLayout } = await import("@/shared/lib/layout-hint");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SecurityTab } = await import("./SecurityTab");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const page = () => document.body.textContent ?? "";
const linkBones = () => page().split(msg("settings.security.connected.link")).length - 1;

void test("the skeleton holds every section, and the status keeps the reads of the sections", async () => {
  // The last visit showed one linked account and one that was not.
  rememberLayout("settings:connected-providers", [
    { provider: "google", linked: true },
    { provider: "github", linked: false },
  ]);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <SecurityTab />
      </TooltipProvider>,
    ),
  );
  await settle();
  try {
    assert.ok(page().includes(msg("settings.security.connected.label")));
    assert.ok(page().includes(msg("settings.security.macs.label")));
    assert.equal(linkBones(), 1, "only the account that was not linked has a Link button");

    const providers = () => asked.filter((path) => path.endsWith("/providers")).length;
    const before = [...asked];
    assert.equal(providers(), 1);
    const statusPath = asked
      .find((path) => path.endsWith("/security"))!
      .split("/")
      .at(-1)!;
    await React.act(async () =>
      held[statusPath]!({
        totp_enabled: false,
        recovery_codes_remaining: 0,
        passkeys: [],
        identities: [],
      }),
    );
    await settle();
    assert.deepEqual(asked, before, "no section reads again");
    assert.equal(linkBones(), 2, "the status is here, so its links count, not the last ones");
  } finally {
    await React.act(async () => root.unmount());
  }
});

void test("a failed read of the sign-in providers hides them and keeps the last layout", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const label = msg("settings.security.connected.label");
  const last = [{ provider: "google", linked: true }];
  rememberLayout("settings:connected-providers", last);
  try {
    await React.act(async () =>
      root.render(
        <TooltipProvider>
          <SecurityTab />
        </TooltipProvider>,
      ),
    );
    await settle();
    await React.act(async () =>
      held["security"]!({
        totp_enabled: false,
        recovery_codes_remaining: 0,
        passkeys: [],
        identities: [],
      }),
    );
    await settle();
    assert.ok(page().includes(label));
    // next-auth answers null when its request fails.
    await React.act(async () => held["providers"]!(null));
    await settle();
    assert.ok(!page().includes(label));
    assert.equal(JSON.stringify(layoutHint("settings:connected-providers")), JSON.stringify(last));
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
