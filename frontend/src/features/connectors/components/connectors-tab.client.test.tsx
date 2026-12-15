/*
 * node --test cannot load .tsx, so connectors-tab.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ConnectorStatus } from "@/shared/lib/api";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/#oauth_flow=connector%3Agithub&oauth_state=s&oauth_code=c",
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
// A focused card scrolls itself into view; jsdom has no layout to scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

/** A connector list where only GitHub can be linked, linked or not. */
function list(linked: boolean): { connectors: ConnectorStatus[] } {
  return {
    connectors: [
      {
        provider: "github",
        connected: linked,
        status: linked ? "connected" : null,
        account_label: linked ? "octo-linked" : null,
        auth_method: linked ? "oauth" : null,
        oauth_available: true,
        relay_available: false,
        picker_available: false,
        connected_at: linked ? "2026-11-07T10:00:00Z" : null,
      },
    ],
  };
}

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
const relays: Array<ReturnType<typeof deferred>> = [];
const saves: Array<ReturnType<typeof deferred>> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://api.example.test").pathname;
  const answer = deferred();
  if (path === "/connectors" && (init?.method ?? "GET") === "GET") gets.push(answer);
  else if (path === "/connectors/github/oauth/finish") finishes.push(answer);
  else if (path === "/local/hosted-link/connectors/github" && init?.method === "POST") relays.push(answer);
  else if (path === "/connectors/github/credentials" && init?.method === "PUT") saves.push(answer);
  // The MCP server list renders above the cards; mcp-connections-list.client.test.tsx covers it.
  else if (path === "/mcp/connections") answer.resolve({ connections: [] });
  else if (path === "/mcp/connections/directory") answer.resolve({ presets: [] });
  else throw new Error(`unexpected request ${init?.method ?? "GET"} ${path}`);
  return answer.promise;
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SettingsModalProvider, useSettingsModal } = await import("@/features/settings");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ConnectorsTab } = await import("./ConnectorsTab");

after(() => dom.window.close());

void test("a mount GET that answers after the finish does not hide the new link", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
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
    assert.equal(gets.length, 1);
    assert.equal(finishes.length, 1);

    // The finish answers first with the linked list. The tab loads the list again.
    await React.act(async () => finishes[0]!.resolve(list(true)));
    assert.equal(gets.length, 2);

    // The mount GET started before the link, so it answers with the old list.
    // The tab keeps the linked card while it reloads, and the old list never replaces it.
    await React.act(async () => gets[0]!.resolve(list(false)));
    assert.match(container.textContent ?? "", /octo-linked/);
    await React.act(async () => gets[1]!.resolve(list(true)));
    assert.match(container.textContent ?? "", /octo-linked/);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

/** A Mac app list: GitHub has no local OAuth app, and the hosted account can relay it. */
function relayList(linked: boolean): { connectors: ConnectorStatus[] } {
  const [github] = list(linked).connectors;
  return { connectors: [{ ...github!, oauth_available: false, relay_available: !linked }] };
}

void test("the Mac app Connect button copies the hosted link, and opens hosted when there is none", async () => {
  const opened: string[] = [];
  dom.window.open = ((url: string) => {
    opened.push(url);
    return null;
  }) as typeof dom.window.open;
  gets.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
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
    await React.act(async () => gets[0]!.resolve(relayList(false)));
    assert.doesNotMatch(container.textContent ?? "", /isn't set up/);
    const button = container.querySelector<HTMLButtonElement>(
      `button[aria-label="${buildActiveCatalog("en")["connectors.github.oauth_button"]}"]`,
    );
    assert.ok(button, "the relay Connect button shows");

    // Hosted has no GitHub link yet: the tab opens the hosted connectors page.
    await React.act(async () => button.click());
    await React.act(async () => relays[0]!.resolve({ connected: false }));
    assert.equal(opened.length, 1);
    assert.match(opened[0]!, /\?settings=connectors$/);

    // Back in the app without connecting: one focus tries one copy, later focuses send none.
    await React.act(async () => dom.window.dispatchEvent(new dom.window.Event("focus")));
    await React.act(async () => relays[1]!.resolve({ connected: false }));
    await React.act(async () => dom.window.dispatchEvent(new dom.window.Event("focus")));
    assert.equal(relays.length, 2);

    // After connecting on hosted, a click copies the link.
    await React.act(async () => button.click());
    await React.act(async () => relays[2]!.resolve({ connected: true }));
    await React.act(async () => gets[1]!.resolve(relayList(true)));
    assert.match(container.textContent ?? "", /octo-linked/);
    assert.equal(opened.length, 1);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a sign-in deep link frames the connector and its sign-in button until the first press or key", async () => {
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
      // The run wizard asks Settings to open on GitHub, as it does for an unlinked host.
      await React.act(async () => settings!.openTo("connectors", "github"));
      await React.act(async () => root.render(tree(true)));
      await React.act(async () => gets[0]!.resolve(relayList(false)));
      await React.act(() => new Promise((done) => setTimeout(done, 50)));
      const button = container.querySelector<HTMLButtonElement>(
        `button[aria-label="${buildActiveCatalog("en")["connectors.github.oauth_button"]}"]`,
      );
      assert.ok(button, "the sign-in button shows, with no credentials form over it");
      assert.match(button.className, /ring-2/);
      const mask = () => document.body.querySelector(':scope > div[aria-hidden="true"].fixed');
      assert.ok(mask(), "the spotlight dims the page");
      // Keyboard users start on the marked sign-in button. A boolean check: a failed
      // equal on two jsdom nodes prints both trees and does not finish.
      assert.ok(document.activeElement === button, "focus is not on the sign-in button");
      // That focus opens no tooltip: the mask would dim it. A boolean check, as above.
      assert.ok(!document.querySelector('[role="tooltip"]'), "a tooltip opens under the mask");

      // The first press, a pointer or a key, ends the spotlight.
      await React.act(async () => {
        dom.window.dispatchEvent(
          end === "keydown"
            ? new dom.window.KeyboardEvent("keydown", { key: "Tab" })
            : new dom.window.Event("pointerdown"),
        );
      });
      assert.ok(!mask(), `${end} leaves the page dimmed`);
      assert.doesNotMatch(button.className, /ring-2/, end);
    } finally {
      await React.act(async () => root.unmount());
      container.remove();
    }
  }
});

void test("a failed reload after a save keeps the cards, the new link too", async () => {
  gets.length = 0;
  const en = buildActiveCatalog("en");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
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
    await React.act(async () => gets[0]!.resolve(list(false)));
    const addKey = [
      ...container.querySelectorAll<HTMLButtonElement>(
        `button[aria-label="${en["settings.keys.add"]}"]`,
      ),
    ].find((b) => b.closest(".rounded-lg")?.textContent?.includes(en["connectors.github.name"]!));
    assert.ok(addKey, "the GitHub add-token button shows");
    await React.act(async () => addKey.click());
    const input = container.querySelector<HTMLInputElement>("#connector-github-token");
    assert.ok(input, "the token field shows");
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        "token-value",
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    const save = [...container.querySelectorAll<HTMLButtonElement>("button")].find(
      (b) => b.textContent?.trim() === en["settings.keys.save"],
    );
    assert.ok(save, "the save button shows");
    await React.act(async () => save.click());
    await React.act(async () => saves[0]!.resolve(list(true)));
    assert.match(container.textContent ?? "", /octo-linked/);

    // The save tells other views to reload; the tab's own reload fails.
    assert.equal(gets.length, 2);
    await React.act(async () => gets[1]!.resolve({ detail: "boom" }, 500));
    assert.match(container.textContent ?? "", /octo-linked/);
    assert.ok(
      !(container.textContent ?? "").includes(en["connectors.error"]!),
      "the error row replaced the cards",
    );
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
