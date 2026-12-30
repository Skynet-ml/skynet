/*
 * node --test cannot load .tsx, so connectors-tab.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ConnectorStatus, McpConnection } from "@/shared/lib/api";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/#oauth_flow=connector%3Anotion&oauth_state=s&oauth_code=c",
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
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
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
  // The spotlight mask animates an SVG cut-out.
  SVGElement: dom.window.SVGElement,
});
// A focused connect button scrolls itself into view; jsdom has no layout to scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

/** A link list where only Notion can be linked, linked or not. */
function list(linked: boolean): { connectors: ConnectorStatus[] } {
  return {
    connectors: [
      {
        provider: "notion",
        connected: linked,
        status: linked ? "connected" : null,
        account_label: linked ? "octo-linked" : null,
        auth_method: linked ? "oauth" : null,
        oauth_available: true,
        connected_at: linked ? "2026-11-07T10:00:00Z" : null,
      },
    ],
  };
}

/** The built-in Notion MCP server of the directory. */
const NOTION_PRESET = {
  name: "notion",
  title: "Notion",
  url: "https://mcp.notion.com/mcp",
  connected: false,
};

/** The dataset row that the backend lists for a linked Notion. */
const NOTION_ROW: McpConnection = {
  id: "ds-notion",
  name: "notion",
  title: "Notion",
  server_url: "",
  status: "connected",
  enabled: true,
  last_error: null,
  tool_approvals: {},
};

/** A fetch answer that the test sends by hand, as a success or a server error. */
function deferred() {
  let resolve: (body: unknown, status?: number) => void = () => {};
  const promise = new Promise<Response>((done) => {
    resolve = (body, status = 200) =>
      done(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      );
  });
  return { promise, resolve };
}

const gets: Array<ReturnType<typeof deferred>> = [];
const finishes: Array<ReturnType<typeof deferred>> = [];
let connections: McpConnection[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://api.example.test").pathname;
  const answer = deferred();
  if (path === "/connectors" && (init?.method ?? "GET") === "GET") gets.push(answer);
  else if (path === "/connectors/notion/oauth/finish") finishes.push(answer);
  // mcp-connections-list.client.test.tsx covers the list itself.
  else if (path === "/mcp/connections") answer.resolve({ connections });
  else if (path === "/mcp/connections/directory") answer.resolve({ presets: [NOTION_PRESET] });
  else if (path === "/local/mcp/servers") answer.resolve({ servers: [] });
  else throw new Error(`unexpected request ${init?.method ?? "GET"} ${path}`);
  return answer.promise;
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SettingsModalProvider, useSettingsModal } = await import("@/features/settings");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ConnectorsTab } = await import("./ConnectorsTab");
const { importProviders } = await import("./providers");

after(() => dom.window.close());

/**
 * Let a wait look 5 s longer, up to its next real tick. A mocked setInterval would
 * also catch the frame timer of jsdom, which then never stops, and the file hangs.
 */
async function skipFiveSeconds() {
  const realNow = performance.now.bind(performance);
  mock.method(performance, "now", () => realNow() + 5000);
  await React.act(() => new Promise((done) => setTimeout(done, 600)));
}

void test("a sign-in finish shows bones, then the list loads the new link", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const progress = () => container.querySelector("[role=progressbar]");
  try {
    await React.act(async () => {
      root.render(
        <SettingsModalProvider>
          <TooltipProvider>
            <ConnectorsTab />
          </TooltipProvider>
        </SettingsModalProvider>,
      );
    });
    // The fragment is read after the first render, so one list read starts before
    // the bones replace the list. The bones show until the finish answers.
    assert.equal(finishes.length, 1);
    assert.equal(gets.length, 1);
    assert.ok(!container.querySelector("#mcp-connections-heading"));
    assert.equal(dom.window.location.hash, "");
    assert.ok(!progress(), "a short finish shows no progress line");
    await skipFiveSeconds();
    assert.equal(progress()?.getAttribute("aria-label"), "Signing in…");

    connections = [NOTION_ROW];
    await React.act(async () => finishes[0]!.resolve(list(true)));
    assert.notEqual(progress()?.getAttribute("aria-label"), "Signing in…");
    await React.act(() => new Promise((done) => setTimeout(done, 0)));
    // The list mounts again and reads the links as they are after the finish.
    assert.equal(gets.length, 2);
    await React.act(async () => gets[1]!.resolve(list(true)));
    // The early read answers last, with the old links; the unmounted list drops it.
    await React.act(async () => gets[0]!.resolve(list(false)));
    const row = container.querySelector('[data-mcp-connection="ds-notion"]');
    assert.ok(row, "the Notion row shows");
    assert.match(row.textContent ?? "", /Connected/);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    connections = [];
    mock.restoreAll();
  }
});

void test("a sign-in deep link frames the preset connect button until the first press or key", async () => {
  for (const end of ["pointerdown", "keydown"] as const) {
    gets.length = 0;
    let settings: ReturnType<typeof useSettingsModal> | null = null;
    function Probe() {
      settings = useSettingsModal();
      return null;
    }
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const tree = (showTab: boolean) => (
      <SettingsModalProvider>
        <Probe />
        <TooltipProvider>{showTab && <ConnectorsTab />}</TooltipProvider>
      </SettingsModalProvider>
    );
    try {
      await React.act(async () => root.render(tree(false)));
      // An import asks Settings to open on Notion, as it does for an unlinked provider.
      await React.act(async () => settings!.openTo("connectors", "notion"));
      await React.act(async () => root.render(tree(true)));
      await React.act(async () => gets[0]!.resolve(list(false)));
      await React.act(() => new Promise((done) => setTimeout(done, 50)));
      const button = container.querySelector<HTMLButtonElement>('[data-mcp-connect="notion"]');
      assert.ok(button, "the Notion connect button shows");
      // The whole card gets the frame, and the button is inside it.
      const card = button.closest("li")!;
      assert.match(card.className, /ring-2/);
      const mask = () => document.body.querySelector(':scope > div[aria-hidden="true"].fixed');
      assert.ok(mask(), "the spotlight dims the page");
      // A boolean check: a failed equal on two jsdom nodes prints both trees and does not finish.
      assert.ok(document.activeElement === button, "focus is not on the connect button");

      // The first press, a pointer or a key, ends the spotlight.
      await React.act(async () => {
        dom.window.dispatchEvent(
          end === "keydown"
            ? new dom.window.KeyboardEvent("keydown", { key: "Tab" })
            : new dom.window.Event("pointerdown"),
        );
      });
      assert.ok(!mask(), `${end} leaves the page dimmed`);
      assert.doesNotMatch(card.className, /ring-2/, end);
    } finally {
      await React.act(async () => root.unmount());
      container.remove();
    }
  }
});

void test("the import menu lists linked providers from the link status, and always Hugging Face", () => {
  const linked = list(true).connectors[0]!;
  const byProvider = (statuses: ConnectorStatus[]) => (id: string) =>
    statuses.find((s) => s.provider === id) ?? null;
  // Hugging Face imports public datasets with no link.
  assert.deepEqual([...importProviders([], byProvider([]))], ["huggingface"]);
  // A Mac copy of the web link makes no dataset row; the link status lists it.
  assert.ok(importProviders([], byProvider([linked])).has("notion"));
  // A remote connection or a custom server with the provider's name does not hide the link.
  const remote = { ...NOTION_ROW, id: "remote", server_url: "https://mcp.example.test/mcp" };
  assert.ok(importProviders([remote], byProvider([linked])).has("notion"));
  // A dataset row that the user switched off or that needs sign-in does not import.
  assert.ok(importProviders([NOTION_ROW], byProvider([])).has("notion"));
  assert.ok(
    !importProviders([{ ...NOTION_ROW, enabled: false }], byProvider([linked])).has("notion"),
  );
  assert.ok(
    !importProviders([{ ...NOTION_ROW, status: "needs_auth" }], byProvider([linked])).has("notion"),
  );
});

void test("the Mac app shows one list with no tabs, also after a deep link", async () => {
  const env = dom.window as unknown as { __APP_ENV__?: unknown };
  env.__APP_ENV__ = { apiUrl: "https://api.example.test", localMode: true };
  try {
    for (const deepLink of [false, true]) {
      gets.length = 0;
      let settings: ReturnType<typeof useSettingsModal> | null = null;
      function Probe() {
        settings = useSettingsModal();
        return null;
      }
      const container = document.createElement("div");
      document.body.append(container);
      const root = createRoot(container);
      const tree = (showTab: boolean) => (
        <SettingsModalProvider>
          <Probe />
          <TooltipProvider>{showTab && <ConnectorsTab />}</TooltipProvider>
        </SettingsModalProvider>
      );
      try {
        await React.act(async () => root.render(tree(false)));
        if (deepLink) await React.act(async () => settings!.openTo("connectors", "github"));
        await React.act(async () => root.render(tree(true)));
        assert.equal(container.querySelectorAll('[role="tab"]').length, 0);
        assert.ok(container.querySelector('[data-setup="connectors"]'), "the tour marker shows");
      } finally {
        await React.act(async () => root.unmount());
        container.remove();
      }
    }
  } finally {
    delete env.__APP_ENV__;
  }
});
