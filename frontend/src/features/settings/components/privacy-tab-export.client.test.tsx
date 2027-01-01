import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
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

type Export = { state: string; format: string | null; expires_at: string | null };
const none: Export = { state: "none", format: null, expires_at: null };
const building: Export = { state: "building", format: "csv", expires_at: null };
const ready: Export = { state: "ready", format: "csv", expires_at: "2099-01-01T00:00:00Z" };
const failed: Export = { ...building, state: "failed" };

/** What the server says now, or null when it does not answer. */
let server: Export | null = none;
let starts: string[] = [];
let links = 0;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = new URL(String(input), "https://api.example.test");
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (url.pathname.endsWith("/account/export/status")) {
    return server ? json(server) : json({ detail: "down" }, 503);
  }
  if (url.pathname.endsWith("/account/export/start")) {
    starts.push(url.searchParams.get("format") ?? "");
    server = building;
    return json(server, 202);
  }
  if (url.pathname.endsWith("/account/export/link")) {
    links += 1;
    return server?.state === "ready"
      ? json({ url: `https://files.example.test/${links}` })
      : json({ detail: "gone", code: "accounts.export_not_ready" }, 409);
  }
  return json({});
}) as typeof fetch;

// The test runs the polls of the hook by hand. Every other timer stays real.
let polls: Array<() => void> = [];
const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;
globalThis.setTimeout = ((call: () => void, ms?: number, ...rest: unknown[]) => {
  if (ms !== 3000) return realSetTimeout(call, ms, ...rest);
  polls.push(call);
  return call;
}) as unknown as typeof setTimeout;
globalThis.clearTimeout = ((timer: unknown) => {
  if (typeof timer === "function") polls = polls.filter((call) => call !== timer);
  else realClearTimeout(timer as Parameters<typeof realClearTimeout>[0]);
}) as typeof clearTimeout;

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
const { SessionProvider } = await import("next-auth/react");
const { msg } = await import("@/shared/lib/messages");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { PrivacyTab } = await import("./PrivacyTab");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => realSetTimeout(done, 20)));
const page = () => document.body.textContent ?? "";
const frame = () => document.querySelector<HTMLIFrameElement>("#account-export-download");
const button = (text: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (found) => found.textContent?.trim() === text || found.getAttribute("aria-label") === text,
  );
async function poll() {
  const [next] = polls.splice(0, 1);
  assert.ok(next, "a poll waits");
  await React.act(async () => next());
  await settle();
}
async function startCsv() {
  await React.act(async () => button(msg("settings.privacy.export.action"))!.click());
  await settle();
  const item = button("CSV.zip");
  assert.ok(item, "the menu offers CSV");
  await React.act(async () => item.click());
  await settle();
}
/** Mount the tab on a server state, run `check`, and unmount it. */
async function withTab(state: Export, check: () => Promise<void>) {
  server = state;
  starts = [];
  links = 0;
  polls = [];
  frame()?.remove();
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(
        <SessionProvider
          session={{ user: { email: "fixture@example.test" }, expires: "2099-01-01" }}
          refetchOnWindowFocus={false}
        >
          <TooltipProvider>
            <PrivacyTab />
          </TooltipProvider>
        </SessionProvider>,
      ),
    );
    await settle();
    await check();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

void test("a finished build downloads by itself, and the button stays", async () => {
  await withTab(none, async () => {
    await startCsv();
    assert.deepEqual(starts, ["csv"]);
    assert.ok(page().includes(msg("settings.privacy.export.building")));
    assert.equal(button(msg("settings.privacy.export.action"))?.disabled, true);

    await poll();
    server = null;
    await poll();
    assert.ok(
      page().includes(msg("settings.privacy.export.building")),
      "a lost read changes nothing",
    );
    assert.equal(frame(), null);

    server = ready;
    await poll();
    assert.equal(frame()?.src, "https://files.example.test/1");
    assert.equal(polls.length, 0, "the polls stop");

    await React.act(async () => button(msg("shared.file.download"))!.click());
    await settle();
    assert.equal(frame()?.src, "https://files.example.test/2", "each download gets a new link");
  });
});

void test("a page that opens on a ready export waits for the button", async () => {
  await withTab(ready, async () => {
    assert.equal(links, 0);
    assert.ok(button(msg("shared.file.download")));
    server = none;
    await React.act(async () => button(msg("shared.file.download"))!.click());
    await settle();
    assert.equal(frame(), null);
    assert.equal(
      button(msg("shared.file.download")),
      undefined,
      "an ended file offers a new export",
    );
  });
});

void test("a page that opens during a build follows it to a failure, and starts again", async () => {
  await withTab(building, async () => {
    server = failed;
    await poll();
    assert.ok(page().includes(msg("settings.privacy.export.error")));
    assert.equal(frame(), null);
    await startCsv();
    assert.ok(!page().includes(msg("settings.privacy.export.error")));
    assert.ok(page().includes(msg("settings.privacy.export.building")));
  });
  assert.equal(polls.length, 0, "a closed page asks no more");
});

void test("a long build shows its time", async () => {
  let now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  try {
    await withTab(building, async () => {
      assert.equal(document.querySelector('[role="progressbar"]'), null);
      now = 5000;
      await React.act(async () => mock.timers.tick(5000));
      assert.ok(document.querySelector('[role="progressbar"]'));
      assert.ok(page().includes(msg("settings.privacy.export.progress")));
    });
  } finally {
    mock.timers.reset();
    mock.restoreAll();
  }
});

void test("only a build that began here teaches how long a build takes", async () => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  let now = 0;
  mock.method(performance, "now", () => now);
  try {
    await withTab(building, async () => {
      now += 5000;
      server = ready;
      await poll();
      assert.ok(button(msg("shared.file.download")));
    });
    assert.equal(expectedWait("account-export"), null, "the start of a joined build is not known");

    await withTab(none, async () => {
      await startCsv();
      now += 9000;
      server = ready;
      await poll();
    });
    assert.equal(expectedWait("account-export"), 9000);
  } finally {
    mock.restoreAll();
  }
});
