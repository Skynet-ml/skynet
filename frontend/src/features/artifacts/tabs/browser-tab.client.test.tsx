/*
 * The Browser tab in jsdom, with a fake Mac bridge. node --test cannot load .tsx, so a
 * jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { BrowserBounds, BrowserCommand, BrowserPage } from "./browser-state";
import type { PaneTabs, TabProps } from "./registry";

// A shared module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
dom.window.setInterval = ((f: () => void, ms?: number) =>
  globalThis.setInterval(f, ms)) as unknown as typeof dom.window.setInterval;
dom.window.clearInterval = ((id: number) =>
  globalThis.clearInterval(id)) as unknown as typeof dom.window.clearInterval;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
// The pane has a Browser tab only in local mode.
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "http://mac.test",
  localMode: true,
};
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  NodeFilter: dom.window.NodeFilter,
  MouseEvent: dom.window.MouseEvent,
  Node: dom.window.Node,
  Element: dom.window.Element,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  DocumentFragment: dom.window.DocumentFragment,
  // Radix positions its menus with DOMRect, which jsdom does not have.
  DOMRect: class {
    constructor(
      public x = 0,
      public y = 0,
      public width = 0,
      public height = 0,
    ) {}
    get left() {
      return this.x;
    }
    get top() {
      return this.y;
    }
    get right() {
      return this.x + this.width;
    }
    get bottom() {
      return this.y + this.height;
    }
    static fromRect(r: { x?: number; y?: number; width?: number; height?: number } = {}) {
      return new this(r.x, r.y, r.width, r.height);
    }
  },
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  localStorage: dom.window.localStorage,
  // The pane host and the views it loads read these.
  customElements: dom.window.customElements,
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  fetch: () => new Promise(() => {}),
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// jsdom has no layout, so the page box gets a fixed place.
dom.window.HTMLElement.prototype.getBoundingClientRect = function () {
  // The page box fills its frame, or takes the preset size that its style asks for.
  const page = this.hasAttribute("data-browser-page");
  const box = page || this.firstElementChild?.hasAttribute("data-browser-page");
  const width = page && this.style.width ? parseInt(this.style.width) : 640;
  return { left: 100, top: 50, width: box ? width : 0, height: box ? 480 : 0 } as DOMRect;
};

const { createRoot } = await import("react-dom/client");
const { browserTab, markFreshBrowserTab } = await import("./browser-tab");
const { PaneHost } = await import("../components/PaneHost");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");

const STATE = {
  tabs: [
    {
      tabId: "tab_1",
      url: "https://docs.test/start",
      title: "Docs",
      active: true,
      loading: false,
      agent: false,
    },
    {
      tabId: "tab_2",
      url: "https://other.test/",
      title: "",
      active: false,
      loading: false,
      agent: false,
    },
  ],
  canGoBack: true,
  canGoForward: false,
  driving: null,
};

interface Fake {
  calls: Array<[string, ...unknown[]]>;
  /** What the user's actions sent: all commands but `home`, which each mount sends. */
  commands: BrowserCommand[];
  sent: BrowserCommand[];
  bounds: Array<BrowserBounds | null>;
  emit: (state: unknown) => void;
  listeners: number;
}

const IMPORT_INFO = {
  supported: true,
  sources: [
    { id: "chrome:Default", browser: "chrome", browserName: "Chrome", profileName: "Person 1" },
  ],
  records: [] as Array<{ site: string; importedAt: number }>,
  profiles: false,
  prompt: false,
  lastSource: null,
  touchId: false,
};

function installBridge(
  state: unknown = STATE,
  info: Partial<typeof IMPORT_INFO> = {},
  more: Record<string, unknown> = {},
): Fake {
  const fake: Fake = { calls: [], commands: [], sent: [], bounds: [], emit: () => {}, listeners: 0 };
  const listeners = new Set<(state: unknown) => void>();
  fake.emit = (state) => listeners.forEach((l) => l(state));
  (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop = {
    browser: {
      state: async () => state,
      command: async (command: BrowserCommand) => {
        fake.sent.push(command);
        if (command.type !== "home") fake.commands.push(command);
        return { ok: true };
      },
      setBounds: async (bounds: BrowserBounds | null) => {
        fake.bounds.push(bounds);
      },
      onChanged: (listener: (state: unknown) => void) => {
        listeners.add(listener);
        fake.listeners = listeners.size;
        return () => {
          listeners.delete(listener);
          fake.listeners = listeners.size;
        };
      },
      importInfo: async () => ({ ...IMPORT_INFO, ...info }),
      importSites: async (source: string, texts: { message: string }) => {
        fake.calls.push(["sites", source, texts.message]);
        return {
          ticket: "ticket-1",
          browserName: "Chrome",
          profileName: "Person 1",
          sites: [
            { site: "bank.test", count: 2, lastAccess: 0, kind: "bank" },
            { site: "docs.test", count: 3, lastAccess: 0 },
          ],
        };
      },
      importRun: async (ticket: string, sites: string[]) => {
        fake.calls.push(["run", ticket, sites]);
        return { imported: 5, sites, failedSites: [], browserName: "Chrome" };
      },
      importRemove: async (sites: string[] | null) => {
        fake.calls.push(["remove", sites]);
        return [];
      },
      importPrompt: async (action: string) => {
        fake.calls.push(["prompt", action]);
      },
      clearData: async () => {
        fake.calls.push(["clear"]);
      },
      ...more,
    },
  };
  return fake;
}

after(() => dom.window.close());
const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  delete (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop;
  const { removeRecentPage } = await import("@/shared/lib/browser-prefs");
  const recent = JSON.parse(dom.window.localStorage.getItem("app.browser.recent") ?? "[]");
  for (const url of recent as string[]) removeRecentPage(url);
});

interface Opened {
  opened: string[];
  closed: string[];
}

function Tab({
  active,
  ctx = {},
  id = "t",
  log,
}: {
  active: boolean;
  ctx?: object;
  id?: string;
  log: Opened;
}) {
  const [ref, setRef] = React.useState<string | null>(null);
  const props = {
    active,
    ctx: {
      setTabRef: (_id: string, next: string) => setRef(next),
      tabRefs: () => [ref],
      openTab: (_kind: string, next: string) => log.opened.push(next),
      closeTab: (id: string) => log.closed.push(id),
      ...ctx,
    },
    tab: { id, kind: "browser", ref },
  } as unknown as TabProps;
  return <browserTab.Body {...props} />;
}

async function render(active = true, ctx: object = {}, id = "t") {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const log: Opened = { opened: [], closed: [] };
  await act(async () => root.render(<Tab active={active} ctx={ctx} id={id} log={log} />));
  // The bridge answers in a promise; the tab then binds its page.
  await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
  const rerender = (next: boolean) =>
    act(async () => root.render(<Tab active={next} ctx={ctx} id={id} log={log} />));
  const unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  roots.push(unmount);
  return { host, rerender, unmount, log };
}

function button(host: Element, label: string): HTMLButtonElement {
  const el = host.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
  assert.ok(el, `a button named ${label}`);
  return el;
}

void it("without the Mac bridge the tab says where the browser is", async () => {
  const { host } = await render();
  assert.match(host.textContent ?? "", new RegExp(msg("agent.browser.unavailable")));
  assert.equal(host.querySelector("input"), null);
});

void it("in a small chat window the tab leads back to the browser in the main window", async () => {
  const backs: string[] = [];
  (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop = {
    popOut: { chat: "chat-1", back: async (chat: string) => void backs.push(chat) },
  };
  const { host } = await render();
  const text = host.textContent ?? "";
  assert.ok(text.includes(msg("agent.browser.in_main_title" as Key)));
  assert.ok(!text.includes(msg("agent.browser.unavailable")));
  await act(async () => host.querySelector("button")!.click());
  assert.deepEqual(backs, ["chat-1"]);
});

void it("the page leaves the place of the quit hint free while the hint shows", async (t) => {
  const fake = installBridge();
  let hint: (next: unknown) => void = () => {};
  const { skynetDesktop } = dom.window as unknown as { skynetDesktop: Record<string, unknown> };
  skynetDesktop.behaviour = {
    onQuitHint: (listener: typeof hint) => {
      hint = listener;
      return () => (hint = () => {});
    },
  };
  // The page box ends at 530 px, so in this window it reaches under the hint.
  const { innerHeight } = dom.window;
  Object.assign(dom.window, { innerHeight: 540 });
  try {
    await render();
    const whole = { x: 100, y: 50, width: 640, height: 480 };
    assert.deepEqual(fake.bounds.at(-1), whole);
    t.mock.timers.enable({ apis: ["setTimeout"] });
    hint({ state: "down", mode: "hold" });
    const cut = fake.bounds.at(-1)!;
    assert.deepEqual({ ...cut, height: 0 }, { ...whole, height: 0 });
    assert.ok(cut.y + cut.height <= 540 - 100, "the hint has room below the page");
    hint({ state: "up" });
    assert.deepEqual(fake.bounds.at(-1), cut, "the hint stays for a moment after the keys");
    t.mock.timers.tick(2000);
    assert.deepEqual(fake.bounds.at(-1), whole);
  } finally {
    t.mock.timers.reset();
    Object.assign(dom.window, { innerHeight });
  }
});

void it("binds the active page and shows its address and history buttons", async () => {
  installBridge();
  const { host } = await render();
  assert.equal(host.querySelector("input")?.value, "https://docs.test/start");
  assert.equal(host.querySelector("form")?.getAttribute("dir"), "ltr");
  assert.equal(button(host, msg("agent.browser.back")).disabled, false);
  assert.equal(button(host, msg("agent.browser.forward")).disabled, true);
});

void it("sends the user's commands to the desktop app", async () => {
  const fake = installBridge();
  const { host } = await render();
  await act(async () => {
    button(host, msg("agent.browser.back")).click();
    button(host, msg("agent.browser.reload")).click();
  });
  const input = host.querySelector("input")!;
  await act(async () => {
    const set = Object.getOwnPropertyDescriptor(
      dom.window.HTMLInputElement.prototype,
      "value",
    )!.set!;
    set.call(input, "  example.test/next ");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await act(async () => {
    host
      .querySelector("form")!
      .dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(fake.commands, [
    { type: "back" },
    { type: "reload" },
    { type: "navigate", url: "https://example.test/next" },
  ]);
});

void it("follows the desktop state as it changes", async () => {
  const fake = installBridge();
  const { host } = await render();
  await act(async () =>
    fake.emit({
      tabs: [
        { tabId: "tab_1", url: "https://new.test/a", title: "New", active: true, loading: true },
      ],
      canGoBack: false,
      canGoForward: true,
    }),
  );
  assert.equal(host.querySelector("input")?.value, "https://new.test/a");
  assert.equal(button(host, msg("agent.browser.forward")).disabled, false);
  await act(async () => fake.emit({ tabs: [], canGoBack: false, canGoForward: false }));
  assert.match(host.textContent ?? "", new RegExp(msg("agent.browser.empty")));
});

void it("measures no page while the whole pane is closed, and places it again when the pane opens", async (t) => {
  const fake = installBridge();
  const clocks = new Set<unknown>();
  const { setInterval: start, clearInterval: stop } = dom.window;
  dom.window.setInterval = ((f: () => void, ms?: number) => {
    const id = start(f, ms);
    if (ms === 250) clocks.add(id);
    return id;
  }) as never;
  dom.window.clearInterval = ((id: number) => {
    clocks.delete(id);
    stop(id);
  }) as never;
  t.after(() => Object.assign(dom.window, { setInterval: start, clearInterval: stop }));
  const ctx = { shown: true };
  const { rerender } = await render(true, ctx);
  assert.equal(clocks.size, 1);
  ctx.shown = false;
  await rerender(true);
  assert.equal(clocks.size, 0);
  assert.equal(fake.bounds.at(-1), null);
  ctx.shown = true;
  await rerender(true);
  assert.equal(clocks.size, 1);
  assert.deepEqual(fake.bounds.at(-1), { x: 100, y: 50, width: 640, height: 480 });
});

void it("places the page over its box only while the tab shows, and stops listening on close", async () => {
  const fake = installBridge();
  const { rerender, unmount } = await render(true);
  assert.deepEqual(fake.bounds, [{ x: 100, y: 50, width: 640, height: 480 }]);
  assert.equal(fake.listeners, 1);
  await rerender(false);
  assert.deepEqual(fake.bounds.at(-1), null);
  await rerender(true);
  assert.deepEqual(fake.bounds.at(-1), { x: 100, y: 50, width: 640, height: 480 });
  await unmount();
  assert.equal(fake.bounds.at(-1), null);
  assert.equal(fake.listeners, 0);
});

const page = (tabId: string, title: string, more: Record<string, unknown> = {}) => ({
  tabId,
  url: `https://${tabId}.test/`,
  title,
  active: false,
  loading: false,
  agent: false,
  ...more,
});

void it("shows the using bar on the agent's page, with Take over and Stop", async () => {
  const fake = installBridge({
    tabs: [page("a1", "Agent", { agent: true, active: true, loading: true })],
    canGoBack: false,
    canGoForward: false,
    driving: "a1",
  });
  const { host } = await render();
  const bar = host.querySelector('[role="status"]');
  assert.match(bar?.textContent ?? "", /Skynet is using this page/);
  await act(async () => {
    [...bar!.querySelectorAll("button")]
      .find((b) => b.textContent === msg("agent.browser.take_over"))!
      .click();
    [...bar!.querySelectorAll("button")]
      .find((b) => b.textContent === msg("agent.browser.stop_agent"))!
      .click();
    button(host, msg("agent.browser.stop_loading")).click();
  });
  assert.deepEqual(fake.commands, [
    { type: "takeover", tabId: "a1" },
    { type: "stop-agent" },
    { type: "stop" },
  ]);
  await act(async () =>
    fake.emit({ tabs: [page("a1", "Agent", { agent: true, active: true })], driving: null }),
  );
  assert.equal(host.querySelector('[role="status"]'), null);
  assert.ok(button(host, msg("agent.browser.reload")));
});

const PAGE_BOX = { x: 100, y: 50, width: 640, height: 480 };

function byText(root: ParentNode, selector: string, text: string): HTMLElement {
  const el = [...root.querySelectorAll<HTMLElement>(selector)].find(
    (e) => e.textContent?.trim() === text,
  );
  assert.ok(el, `a ${selector} with the text ${text}`);
  return el;
}

/** Wait for the bridge's promises, then for React. */
const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 0)));

async function openMore(host: Element) {
  await act(async () => {
    button(host, msg("agent.browser.more")).dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
    );
  });
}

/** Open a submenu of the More menu, and give its items by their text. */
async function openSub(host: Element, label: string) {
  await openMore(host);
  const row = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((e) =>
    e.textContent?.startsWith(label),
  );
  assert.ok(row, `a row named ${label}`);
  await act(async () => row.click());
  return (text: string) => byText(document, '[role="menuitem"]', text);
}

const zoomed = (zoom: unknown, more: Record<string, unknown> = {}) => ({
  ...STATE,
  tabs: [{ ...STATE.tabs[0], zoom }],
  ...more,
});

void it("the More menu sets the zoom of the page", async () => {
  const fake = installBridge(zoomed(1.25));
  const { host } = await render();
  const item = await openSub(host, msg("agent.browser.zoom"));
  assert.equal(fake.bounds.at(-1), null, "the page hides under the menu");
  await act(async () => item("150%").click());
  assert.deepEqual(fake.commands, [{ type: "zoom", factor: 1.5 }]);
});

void it("the More menu sets the colors of one page, and only a desktop app that knows them", async () => {
  const fake = installBridge(zoomed(1, { tabs: [{ ...STATE.tabs[0], zoom: 1, colorScheme: "dark" }] }));
  const first = await render();
  const item = await openSub(first.host, msg("agent.browser.color_scheme"));
  await act(async () => item(msg("settings.account.theme.light")).click());
  assert.deepEqual(fake.commands, [{ type: "color-scheme", scheme: "light" }]);
  await first.unmount();
  installBridge(zoomed(1));
  const { host } = await render();
  await openMore(host);
  const rows = [...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent!);
  assert.ok(rows.some((text) => text.startsWith(msg("agent.browser.zoom"))));
  assert.ok(!rows.some((text) => text.startsWith(msg("agent.browser.color_scheme"))));
});

void it("no zoom shows for an older desktop app or on the agent's page", async () => {
  for (const state of [STATE, zoomed(1, { driving: "tab_1" })]) {
    installBridge(state);
    const { host, unmount } = await render();
    await openMore(host);
    const rows = [...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent!);
    assert.ok(rows.some((text) => text.startsWith(msg("agent.browser.page_size"))));
    assert.ok(!rows.some((text) => text.startsWith(msg("agent.browser.zoom"))));
    await unmount();
  }
});

void it("a page size changes the page box, and a size wider than the pane is off", async () => {
  const fake = installBridge();
  const { host } = await render();
  let item = await openSub(host, msg("agent.browser.page_size"));
  const tablet = item(msg("agent.browser.page_size.tablet"));
  assert.ok(tablet.hasAttribute("data-disabled"), "768 does not fit in 640");
  await act(async () => item(msg("agent.browser.page_size.phone")).click());
  await settle();
  const box = host.querySelector<HTMLElement>("[data-browser-page]")!;
  assert.deepEqual([box.style.width, box.style.height], ["390px", "844px"]);
  assert.deepEqual(fake.bounds.at(-1), { ...PAGE_BOX, width: 390 });
  item = await openSub(host, msg("agent.browser.page_size"));
  await act(async () => item(msg("agent.browser.page_size.full")).click());
  await settle();
  assert.deepEqual(fake.bounds.at(-1), PAGE_BOX);
});

void it("the first-run card snoozes with Not now and hides the page while it shows", async () => {
  const fake = installBridge(STATE, { prompt: true });
  const { host } = await render();
  await settle();
  const card = byText(document, "h2", msg("agent.browser.card_title")).closest('[role="dialog"]')!;
  assert.ok(!fake.bounds.at(-1), "the page stays hidden under the card");
  await act(async () => byText(card, "button", msg("agent.browser.card_later")).click());
  await settle();
  assert.deepEqual(fake.calls, [["prompt", "snooze"]]);
  assert.equal(host.querySelector('[role="dialog"]'), null);
  assert.deepEqual(fake.bounds.at(-1), PAGE_BOX);
});

void it("the first-run card leaves the focus alone, and only Esc inside it snoozes", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  chat.focus();
  const fake = installBridge(STATE, { prompt: true });
  await render();
  await settle();
  const card = byText(document, "h2", msg("agent.browser.card_title")).closest('[role="dialog"]')!;
  assert.equal(document.activeElement, chat);
  const esc = (el: Element) =>
    act(async () => {
      el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
  await esc(chat);
  assert.deepEqual(fake.calls, []);
  await esc(byText(card, "button", msg("agent.browser.card_import")));
  chat.remove();
  assert.deepEqual(fake.calls, [["prompt", "snooze"]]);
});

void it("one Import click lists the sites, and imports every listed site by default", async () => {
  const fake = installBridge(STATE, { prompt: true });
  await render();
  await settle();
  await act(async () => byText(document, "button", msg("agent.browser.card_import")).click());
  const dialog = () => document.querySelector('[role="dialog"]')!;
  await settle();
  assert.equal(fake.bounds.at(-1), null);
  // One click on the card goes straight to the site list: no second Import click.
  assert.deepEqual(fake.calls, [
    ["sites", "chrome:Default", "Let Skynet read your Chrome sign-ins?"],
  ]);
  const boxes = [...dialog().querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
  // The first box is Select all; every site is checked at first.
  assert.deepEqual(
    boxes.map((b) => b.checked),
    [true, true, true],
  );
  await act(async () => byText(dialog(), "button", msg("agent.browser.import_action")).click());
  await settle();
  assert.deepEqual(fake.calls.at(-1), ["run", "ticket-1", ["bank.test", "docs.test"]]);
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.deepEqual(fake.bounds.at(-1), PAGE_BOX);
});

void it("an import that the organization refuses says so", async () => {
  installBridge(STATE, { prompt: true }, { importSites: async () => ({ error: "policy" }) });
  await render();
  await settle();
  await act(async () => byText(document, "button", msg("agent.browser.card_import")).click());
  await settle();
  assert.ok(document.body.textContent!.includes(msg("agent.browser.error_policy")));
});

void it("the manage screen removes an imported site", async () => {
  const fake = installBridge(STATE, { records: [{ site: "docs.test", importedAt: 0 }] });
  const { host } = await render();
  await settle();
  await openMore(host);
  await act(async () =>
    byText(document, '[role="menuitem"]', msg("agent.browser.menu_import")).click(),
  );
  await act(async () => byText(document, "button", msg("agent.browser.import_manage")).click());
  await act(async () => button(document.body, "Remove docs.test").click());
  await settle();
  assert.deepEqual(fake.calls, [["remove", ["docs.test"]]]);
});

void it("clears the browsing data only after the confirm", async () => {
  const fake = installBridge();
  const { host } = await render();
  await settle();
  await openMore(host);
  await act(async () =>
    byText(document, '[role="menuitem"]', msg("agent.browser.menu_clear")).click(),
  );
  assert.deepEqual(fake.calls, []);
  assert.equal(fake.bounds.at(-1), null);
  await act(async () => byText(document, "button", msg("agent.browser.clear_confirm")).click());
  await settle();
  assert.deepEqual(fake.calls, [["clear"]]);
});

void it("a failed removal and a failed clear each show an error", async (t) => {
  const error = mock.method(toast, "error", () => "");
  t.after(() => error.mock.restore());
  const fail = async () => {
    throw new Error("no");
  };
  installBridge(
    STATE,
    { records: [{ site: "docs.test", importedAt: 0 }] },
    { importRemove: fail, clearData: fail },
  );
  const first = await render();
  await settle();
  await openMore(first.host);
  await act(async () =>
    byText(document, '[role="menuitem"]', msg("agent.browser.menu_import")).click(),
  );
  await act(async () => byText(document, "button", msg("agent.browser.import_manage")).click());
  await act(async () => button(document.body, "Remove docs.test").click());
  await settle();
  assert.deepEqual(
    error.mock.calls.map((c) => c.arguments[0]),
    [msg("errors.generic")],
  );
  await first.unmount();
  roots.length = 0;

  const { host } = await render();
  await settle();
  await openMore(host);
  await act(async () =>
    byText(document, '[role="menuitem"]', msg("agent.browser.menu_clear")).click(),
  );
  await act(async () => byText(document, "button", msg("agent.browser.clear_confirm")).click());
  await settle();
  assert.equal(error.mock.callCount(), 2);
  // The dialog stays open, so the user can try again.
  assert.ok(byText(document, "button", msg("agent.browser.clear_confirm")));
});

void it("Chrome's tab keys work while the pane has focus", async () => {
  const fake = installBridge();
  const { host } = await render();
  const input = host.querySelector("input")!;
  const press = (init: KeyboardEventInit) =>
    act(async () => {
      input.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init }),
      );
    });
  // jsdom is not a Mac, so Ctrl is the primary key.
  await press({ key: "t", ctrlKey: true });
  await press({ key: "T", ctrlKey: true, shiftKey: true });
  await press({ key: "2", ctrlKey: true });
  await press({ key: "Tab", ctrlKey: true, shiftKey: true });
  await press({ key: "a" });
  assert.deepEqual(fake.commands, [
    { type: "new" },
    { type: "reopen" },
    { type: "select-index", index: 2 },
    { type: "select-step", step: -1 },
  ]);
});

void it("a tab key in a dialog of the pane leaves the pages alone", async () => {
  const fake = installBridge(STATE, { records: [{ site: "docs.test", importedAt: 0 }] });
  const { host } = await render();
  await settle();
  await openMore(host);
  await act(async () =>
    byText(document, '[role="menuitem"]', msg("agent.browser.menu_import")).click(),
  );
  await act(async () => {
    document.querySelector('[role="dialog"]')!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", {
        key: "w",
        ctrlKey: true,
        bubbles: true,
        cancelable: true,
      }),
    );
  });
  assert.deepEqual(fake.commands, []);
});

void it("the import's browser and profile stay as they are while its sites load", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  setBrowserPrefs({ profiles: [{ id: "work", name: "Work" }] });
  let answer = (_: unknown) => {};
  installBridge(STATE, { profiles: true }, {
    importSites: () => new Promise((resolve) => (answer = resolve)),
  });
  try {
    const { host } = await render();
    await settle();
    await openMore(host);
    await act(async () =>
      byText(document, '[role="menuitem"]', msg("agent.browser.menu_import")).click(),
    );
    const locked = () =>
      [msg("agent.browser.import_from"), msg("agent.browser.import_into")].map((label) =>
        document.querySelector(`[role="combobox"][aria-label="${label}"]`)?.hasAttribute("disabled"),
      );
    assert.deepEqual(locked(), [false, false]);
    await act(async () => byText(document, "button", msg("agent.browser.import_action")).click());
    assert.deepEqual(locked(), [true, true]);
    await act(async () => answer({ error: "policy" }));
    assert.deepEqual(locked(), [false, false]);
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

void it("each other page opens in its own app tab", async () => {
  const fake = installBridge();
  const { log } = await render();
  assert.deepEqual(log.opened, ["tab_2"]);
  assert.deepEqual(fake.commands, []);
});

/** Show the real pane with one Browser tab open. */
async function renderPane() {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const own = { id: "browser", kind: "browser", ref: null, pinned: false, preview: false } as const;
  const saved: PaneTabs = { tabs: [own], active: "browser" };
  const chat = (key: string, tabs: PaneTabs) =>
    act(async () =>
      root.render(
        <TooltipProvider>
          <PaneHost changes={null} chatKey={key} conversationId={key} saved={tabs} />
        </TooltipProvider>,
      ),
    );
  await chat("A", saved);
  await settle();
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  const chips = () => [...host.querySelectorAll<HTMLElement>("[data-chip]")];
  return {
    host,
    chat,
    chips,
    front: () => chips().findIndex((c) => c.querySelector('[aria-current="true"]')),
  };
}

void it("a page that opens behind keeps the user's tab in front, and one in front comes forward", async () => {
  const mine = page("u1", "Mine", { active: true });
  const behind = page("a1", "Agent", { agent: true });
  const fake = installBridge({ ...STATE, tabs: [mine] });
  const pane = await renderPane();
  assert.equal(pane.front(), 0);
  await act(async () => fake.emit({ ...STATE, tabs: [mine, behind] }));
  await settle();
  assert.equal(pane.chips().length, 2);
  assert.equal(pane.front(), 0);
  assert.deepEqual(fake.commands, []);
  const popup = page("u2", "Popup", { active: true });
  await act(async () => fake.emit({ ...STATE, tabs: [{ ...mine, active: false }, behind, popup] }));
  await settle();
  assert.equal(pane.front(), 2);
});

void it("a tab whose page opened behind and closed there closes when it shows, with no new page", async () => {
  const mine = page("u3", "Mine", { active: true });
  let now = { ...STATE, tabs: [mine] };
  const fake = installBridge(now, {}, { state: async () => now });
  const pane = await renderPane();
  now = { ...STATE, tabs: [mine, page("a3", "Agent", { agent: true })] };
  await act(async () => fake.emit(now));
  now = { ...STATE, tabs: [mine] };
  await act(async () => fake.emit(now));
  assert.equal(pane.chips().length, 2);
  await act(async () => pane.chips()[1]!.querySelector("button")!.click());
  await settle();
  await settle();
  assert.equal(pane.chips().length, 1);
  assert.equal(pane.front(), 0);
  assert.ok(!fake.commands.some((c) => (c as { type: string }).type === "new"));
});

void it("the last chat's late browser answer opens no tab in a chat that has a tab of its own", async () => {
  const now = { ...STATE, tabs: [page("u4", "Mine", { active: true })] };
  let answer = () => {};
  let slow = false;
  installBridge(now, {}, {
    state: () =>
      slow ? new Promise((resolve) => (answer = () => resolve(now))) : Promise.resolve(now),
  });
  const pane = await renderPane();
  const ask = (kind: string) =>
    act(async () => {
      dom.window.dispatchEvent(
        new dom.window.CustomEvent("skynet:pane-tab-open", { detail: { kind, ref: null, preview: false } }),
      );
    });
  await pane.chat("B", { tabs: [], active: null });
  await settle();
  slow = true;
  await ask("browser");
  slow = false;
  await pane.chat("C", { tabs: [], active: null });
  await ask("details");
  await settle();
  const before = pane.chips().length;
  await act(async () => answer());
  await settle();
  assert.equal(pane.chips().length, before);
});

void it("an app tab with no page asks the desktop for a new one", async () => {
  const fake = installBridge({ ...STATE, tabs: [] });
  await render(true, { tabRefs: () => ["tab_1"] });
  assert.deepEqual(fake.commands, [{ type: "new" }]);
});

void it("closing the app tab closes its page, and a page closed elsewhere closes the app tab", async () => {
  const fake = installBridge();
  const { log } = await render();
  await act(async () => {
    browserTab.onClose?.({ id: "t", kind: "browser", ref: "tab_1" } as never, {} as never);
  });
  assert.deepEqual(fake.commands, [{ type: "close", tabId: "tab_1" }]);
  await act(async () => fake.emit({ ...STATE, tabs: [STATE.tabs[1]] }));
  assert.deepEqual(log.closed, ["t"]);
});

// The path has the type string, so this project does not type-check the desktop source: a
// frontend-only build has no desktop folder, and the desktop tsconfig has other rules.
const desktopBrowser = "../../../../../desktop/src/main/agent-browser" as string;
const { AgentBrowser } = await import(desktopBrowser);
const { openPaneTab, paneTabAction } = await import("./registry");

/** A page of the desktop browser that only keeps its address. */
class FakePage {
  static count = 0;
  /** While set, a load waits for it, as a slow site does. */
  static slow: Promise<void> | null = null;
  id = `sync_${++FakePage.count}`;
  current = "about:blank";
  url = () => this.current;
  title = () => (this.current === "about:blank" ? this.current : "");
  icon = () => null;
  loading = () => false;
  failed = () => "";
  canGoBack = () => false;
  canGoForward = () => false;
  zoom = () => 1;
  colorScheme = () => "system";
  load = async (url: string) => {
    await FakePage.slow;
    this.current = url;
  };
  close() {}
}

/** The real desktop browser and the real pane together: one page of the user, and its tab in front. */
async function renderSynced() {
  const browser = new AgentBrowser(
    { create: () => new FakePage() as never, show: () => {}, emulate: async () => {} },
    () => [],
  );
  const first = browser.newTab();
  await browser.open(first as never, "https://mine.test/");
  const commands: BrowserCommand[] = [];
  // Messages from the desktop, oldest first. `calm` gives each its own render, as real messages can have.
  const inbox: Array<() => void> = [];
  const broken = { close: null as (() => Promise<unknown>) | null };
  const fake = installBridge(
    browser.state(),
    {},
    {
      state: () => {
        const state = browser.state();
        return new Promise((resolve) => inbox.push(() => resolve(state)));
      },
      command: async (command: BrowserCommand) => {
        commands.push(command);
        if (command.type === "close" && broken.close) return broken.close();
        await browser.command(command as never);
        return { ok: true };
      },
    },
  );
  browser.onChange(() => {
    const state = browser.state();
    inbox.push(() => fake.emit(state));
  });
  const pane = await renderPane();
  const calm = async () => {
    for (let quiet = 0; quiet < 4; quiet++) {
      const next = inbox.shift();
      if (next) {
        quiet = -1;
        await act(async () => next());
      }
      await settle();
    }
  };
  await calm();
  const pages = () => browser.state().tabs;
  const chip = (i: number) => pane.chips()[i]!.querySelector("button")!;
  return {
    browser,
    fake,
    pane,
    pages,
    broken,
    /** Send a state now that arrives before the answer to the next command. */
    late: () => {
      const state = browser.state();
      inbox.push(() => fake.emit(state));
    },
    /** Pick an item of a tab's right-click menu. */
    menu: async (i: number, item: "close" | "close_others" | "close_right") => {
      await act(async () => {
        chip(i).dispatchEvent(
          new dom.window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 }),
        );
      });
      await act(async () =>
        byText(document, '[role="menuitem"]', msg(`artifacts.tab_menu.${item}`)).click(),
      );
      await calm();
    },
    calm,
    /** The index of the active page, and of the tab in front. They must agree. */
    at: () => [pages().findIndex((p: BrowserPage) => p.active), pane.front()],
    selects: () => commands.filter((c) => c.type === "select").length,
    command: async (command: BrowserCommand) => {
      await browser.command(command as never);
      await calm();
    },
    click: async (i: number) => {
      await act(async () => chip(i).click());
      await calm();
    },
    /** Click tabs with no time between the clicks for the desktop to answer. */
    clickFast: async (...order: number[]) => {
      for (const i of order) await act(async () => chip(i).click());
      await calm();
    },
    /** Give the pane the live result of a browser tool, and do `meanwhile` before the desktop answers. */
    result: async (meanwhile: () => Promise<void>) => {
      const action = paneTabAction("navigate", "ok", "", true);
      assert.ok(action?.type === "open");
      await act(async () => void openPaneTab(action.tab));
      await meanwhile();
      await calm();
    },
    /** Run one tool of the agent, and give its live result to the pane as the chat does. */
    tool: async (name: string, input: Record<string, unknown>) => {
      const result = await browser.run("A", name, input as never);
      await calm();
      const action = paneTabAction(name, result.isError ? "error" : "ok", "", true);
      if (action?.type === "open") await act(async () => void openPaneTab(action.tab));
      await calm();
    },
    open: async (kind: "library" | "browser") => {
      await act(async () => void openPaneTab({ kind, ref: null, preview: false }));
      await calm();
    },
  };
}

void it("a click on the first tab after Cmd+T makes its page the active one", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  assert.deepEqual(w.at(), [1, 1]);
  for (const i of [0, 1, 0]) {
    await w.click(i);
    assert.deepEqual(w.at(), [i, i]);
  }
  // One select for each click, and none from the tab that went behind.
  assert.equal(w.selects(), 3);
  // An address that the user types goes to the page that the tab shows.
  await w.command({ type: "navigate", url: "https://typed.test/" });
  assert.deepEqual(
    w.pages().map((p: BrowserPage) => p.url),
    ["https://typed.test/", "about:blank"],
  );
});

void it("a page that the desktop makes active brings its tab to the front", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  await w.command({ type: "select-index", index: 1 });
  assert.deepEqual(w.at(), [0, 0]);
  await w.command({ type: "select-step", step: 1 });
  assert.deepEqual(w.at(), [1, 1]);
  await w.command({ type: "select-step", step: 1 });
  assert.deepEqual(w.at(), [0, 0]);
  assert.equal(w.selects(), 0);
});

void it("tabs_select shows the agent's page, and its next navigate keeps the user's page", async () => {
  const w = await renderSynced();
  await w.tool("tabs_create", {});
  assert.deepEqual(w.at(), [0, 0]);
  await w.tool("tabs_select", { tabId: w.pages()[1]!.tabId });
  assert.deepEqual(w.at(), [1, 1]);
  await w.tool("navigate", { url: "https://next.test/" });
  assert.deepEqual(w.at(), [1, 1]);
  assert.deepEqual(
    w.pages().map((p: BrowserPage) => p.url),
    ["https://mine.test/", "https://next.test/"],
  );
  assert.equal(w.selects(), 0);
});

void it("an agent page that opens behind leaves the user on the second tab", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  await w.tool("tabs_create", {});
  assert.equal(w.pane.chips().length, 3);
  assert.deepEqual(w.at(), [1, 1]);
});

void it("an agent page that opens in front stays in front after its result, also on navigate", async () => {
  const w = await renderSynced();
  await w.tool("tabs_create", { foreground: true });
  assert.deepEqual(w.at(), [1, 1]);
  await w.tool("navigate", { url: "https://agent.test/" });
  assert.deepEqual(w.at(), [1, 1]);
  assert.equal(w.pages()[0]!.url, "https://mine.test/");
});

void it("with another kind of tab in front, a browser result opens the active page's tab", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  await w.open("library");
  assert.equal(w.pane.front(), 2);
  await w.tool("navigate", { url: "https://agent.test/" });
  assert.deepEqual(w.at(), [1, 1]);
  assert.equal(w.pages()[0]!.url, "https://mine.test/");
  // A page that opened in front while no Browser tab showed has no tab yet.
  await w.open("library");
  await w.tool("tabs_create", { foreground: true });
  assert.equal(w.pane.chips().length, 4);
  assert.deepEqual([w.pages().findIndex((p: BrowserPage) => p.active), w.pane.front()], [2, 3]);
  assert.equal(w.selects(), 0);
});

void it("a page that closes while its tab is hidden takes only that tab away", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  await w.command({ type: "close", tabId: w.pages()[0]!.tabId });
  assert.deepEqual(w.at(), [0, 1]);
  await w.click(0);
  assert.equal(w.pane.chips().length, 1);
  assert.equal(w.pages().length, 1);
  assert.deepEqual(w.at(), [0, 0]);
});

void it("fast clicks end on the last tab, and pane and desktop agree", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  for (const order of [
    [0, 1],
    [0, 1, 0],
    [1, 0, 1, 0, 1],
  ]) {
    await w.clickFast(...order);
    assert.deepEqual(w.at(), [order.at(-1), order.at(-1)]);
  }
  // A click and a desktop change at the same time also end in agreement.
  await act(async () => {
    w.pane.chips()[0]!.querySelector("button")!.click();
    void w.browser.command({ type: "new" } as never);
  });
  await w.calm();
  const [active, front] = w.at();
  assert.equal(active, front);
});

void it("a pane that closes and opens again shows the active page, with one tab for it", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  while (roots.length) await roots.pop()!();
  await w.command({ type: "select-index", index: 1 });
  const again = await renderPane();
  await w.calm();
  assert.equal(again.chips().length, 2);
  assert.equal(again.front(), 0);
  assert.equal(
    w.pages().findIndex((p: BrowserPage) => p.active),
    0,
  );
  await act(async () => again.chips()[1]!.querySelector("button")!.click());
  await w.calm();
  assert.equal(
    w.pages().findIndex((p: BrowserPage) => p.active),
    1,
  );
  assert.equal(again.front(), 1);
});

type Synced = Awaited<ReturnType<typeof renderSynced>>;

/** The kept pages each have one tab, and the tab in front shows the active page. */
function assertKept(w: Synced, kept: string[], front: number) {
  assert.deepEqual(
    w.pages().map((p: BrowserPage) => p.tabId),
    kept,
  );
  assert.equal(w.pane.chips().length, kept.length);
  assert.deepEqual(w.at(), [front, front]);
}

for (const [name, count, front, on, item, kept] of [
  ["3 tabs, close others on the first, which is in front", 3, 0, 0, "close_others", [0]],
  ["3 tabs, close others on the first, with a closed tab in front", 3, 2, 0, "close_others", [0]],
  ["3 tabs, close others on the middle one, with the first in front", 3, 0, 1, "close_others", [1]],
  ["3 tabs, close after the first, which is in front", 3, 0, 0, "close_right", [0]],
  ["3 tabs, close after the first, with a closed tab in front", 3, 1, 0, "close_right", [0]],
  ["4 tabs, close others on the second, which is in front", 4, 1, 1, "close_others", [1]],
  ["4 tabs, close others on the last, with the first in front", 4, 0, 3, "close_others", [3]],
  ["4 tabs, close after the second, with the third in front", 4, 2, 1, "close_right", [0, 1]],
] as const) {
  void it(`closed tabs do not come back: ${name}`, async () => {
    const w = await renderSynced();
    for (let i = 1; i < count; i++) await w.command({ type: "new" });
    await w.click(front);
    assert.deepEqual(w.at(), [front, front]);
    const ids = w.pages().map((p: BrowserPage) => p.tabId);
    await w.menu(on, item);
    assertKept(
      w,
      kept.map((i) => ids[i]),
      kept.findIndex((i) => i === on),
    );
  });
}

void it("a closed tab does not come back from an older state on its way", async () => {
  for (const closed of [0, 1]) {
    const w = await renderSynced();
    await w.command({ type: "new" });
    const ids = w.pages().map((p: BrowserPage) => p.tabId);
    w.late();
    await w.menu(closed, "close");
    assertKept(w, [ids[1 - closed]], 0);
    while (roots.length) await roots.pop()!();
  }
});

void it("a page that did not close gets one tab again, and can close later", async () => {
  for (const close of [
    async () => ({ error: "busy" }),
    async () => Promise.reject(new Error("gone")),
  ]) {
    const w = await renderSynced();
    await w.command({ type: "new" });
    const ids = w.pages().map((p: BrowserPage) => p.tabId);
    w.broken.close = close;
    await w.menu(1, "close");
    assert.equal(w.pages().length, 2);
    assert.equal(w.pane.chips().length, 2);
    assert.deepEqual(w.at(), [w.pane.front(), w.pane.front()]);
    w.broken.close = null;
    await w.menu(1, "close");
    assertKept(w, [ids[0]], 0);
    while (roots.length) await roots.pop()!();
  }
});

void it("a page behind that did not close gets its tab again", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  w.broken.close = async () => ({ error: "busy" });
  await w.menu(0, "close");
  assert.equal(w.pages().length, 2);
  assert.equal(w.pane.chips().length, 2);
});

void it("a new tab does not take a page that is closing", async () => {
  const w = await renderSynced();
  let finish = () => {};
  w.broken.close = () => new Promise((resolve) => (finish = () => resolve({ ok: true })));
  await w.menu(0, "close");
  assert.equal(w.pages().length, 1);
  await w.open("browser");
  assert.equal(w.pages().length, 2, "the new tab asked for its own page");
  finish();
  await w.calm();
});

void it("a page that the user closes does not come back from the agent's result", async () => {
  for (const count of [1, 2]) {
    const w = await renderSynced();
    if (count === 2) await w.command({ type: "new" });
    await w.open("library");
    const chips = w.pane.chips().length;
    // The user closes the active page before the pane knows which page is active.
    await w.result(() => w.menu(count - 1, "close"));
    assert.equal(w.pages().length, count - 1);
    assert.equal(w.pane.chips().length, chips - 1);
    assert.equal(w.pane.front(), chips - 2);
    while (roots.length) await roots.pop()!();
  }
  // The close is complete before the result comes.
  const w = await renderSynced();
  await w.open("library");
  await w.menu(0, "close");
  await w.result(async () => {});
  assert.equal(w.pages().length, 0);
  assert.equal(w.pane.chips().length, 1);
  // A request to open the browser still opens a new page.
  await w.open("browser");
  assert.equal(w.pages().length, 1);
  assert.equal(w.pane.chips().length, 2);
});

void it("a chat change shows the new chat's page, also when both tabs have the same id", async () => {
  const w = await renderSynced();
  await w.command({ type: "new" });
  await w.click(0);
  const [first, second] = w.pages().map((p: BrowserPage) => p.tabId);
  const before = w.selects();
  const tab = {
    id: "browser",
    kind: "browser",
    ref: second,
    pinned: false,
    preview: false,
  } as const;
  await w.pane.chat("B", { tabs: [tab], active: "browser" });
  await w.calm();
  assert.equal(w.pages().find((p: BrowserPage) => p.active)?.tabId, second);
  assert.equal(w.selects(), before + 1);
  await w.command({ type: "navigate", url: "https://typed.test/" });
  assert.ok(w.fake.bounds.at(-1), "the page shows in the pane");
  const url = (id: string) => w.pages().find((p: BrowserPage) => p.tabId === id)?.url;
  assert.equal(url(second!), "https://typed.test/");
  assert.equal(url(first!), "https://mine.test/");
});

void it("a tab that the user just opened asks for a new page and leaves the open one", async () => {
  const fake = installBridge(STATE);
  markFreshBrowserTab("t");
  const refs: string[] = [];
  await render(true, { setTabRef: (_id: string, ref: string | null) => void refs.push(ref ?? "") });
  assert.deepEqual(fake.commands[0], { type: "new" });
  assert.deepEqual(refs, []);
  const own = page("tab_new", "New", { active: true });
  await act(async () =>
    fake.emit({ ...STATE, tabs: [...STATE.tabs.map((t) => ({ ...t, active: false })), own] }),
  );
  assert.deepEqual(refs, ["tab_new"]);
});

void it("the Overview tab offers no Browser while each page the desktop app keeps has a tab", async () => {
  const w = await renderSynced();
  const newTab = () => act(async () => button(document.body, msg("artifacts.new_tab")).click());
  const offered = () => {
    const rows = [...document.querySelectorAll("[data-new-tab] button")];
    assert.ok(rows.length > 0);
    return rows.some((row) => row.textContent === msg("agent.browser.tab"));
  };
  while (w.pages().length < 11) await w.command({ type: "new" });
  await newTab();
  assert.equal(offered(), true);
  await w.click(0);
  await w.command({ type: "new" });
  await assert.rejects(w.command({ type: "new" }), /12 tabs/);
  // The Overview tab is in the strip too.
  assert.equal(w.pane.chips().length, 13);
  await newTab();
  assert.equal(offered(), false);
  await w.menu(0, "close");
  assert.equal(offered(), true);
});

const blankPage = (tabId: string, more: Record<string, unknown> = {}) =>
  page(tabId, "about:blank", { url: "about:blank", active: true, ...more });

void it("a tab with no page shows the New tab page, never its internal address", async () => {
  const fake = installBridge({ ...STATE, tabs: [blankPage("blank_1")] });
  const { host } = await render();
  const box = host.querySelector("[data-browser-page]")!;
  assert.ok(box.textContent?.includes(msg("artifacts.new_tab")));
  assert.ok(box.textContent?.includes(msg("agent.browser.empty")));
  assert.doesNotMatch(host.innerHTML, /about:blank/);
  const input = host.querySelector("input")!;
  assert.equal(input.value, "");
  assert.equal(document.activeElement, input);
  // The browser's own empty page would cover it.
  assert.deepEqual(
    fake.bounds.filter((b) => b !== null),
    [],
  );
  const site = page("blank_1", "", { url: "https://docs.test/", active: true, loading: true });
  await act(async () => fake.emit({ ...STATE, tabs: [site] }));
  assert.equal(input.value, "https://docs.test/");
  assert.equal(box.querySelector("[data-empty]"), null);
  assert.deepEqual(fake.bounds.at(-1), { x: 100, y: 50, width: 640, height: 480 });
});

void it("a new tab takes the cursor once, and never from the chat box or for the agent", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  try {
    installBridge({ ...STATE, tabs: [blankPage("blank_2")] });
    chat.focus();
    const first = await render();
    assert.equal(document.activeElement, chat);
    chat.blur();
    await first.rerender(false);
    await first.rerender(true);
    assert.equal(document.activeElement, document.body);
    await first.unmount();

    installBridge({ ...STATE, tabs: [blankPage("blank_3", { agent: true })] });
    await render();
    assert.equal(document.activeElement, document.body);
  } finally {
    chat.remove();
  }
});

void it("a new tab waits for an open menu, and takes the cursor when the menu closes", async () => {
  const menu = document.createElement("div");
  menu.setAttribute("data-radix-popper-content-wrapper", "");
  menu.innerHTML = '<div role="menu"></div>';
  document.body.append(menu);
  try {
    installBridge({ ...STATE, tabs: [blankPage("blank_menu")] });
    const { host } = await render();
    assert.ok(document.activeElement !== host.querySelector("input"));
    menu.remove();
    await settle();
    assert.ok(document.activeElement === host.querySelector("input"));
  } finally {
    menu.remove();
  }
});

// These compare with `===`: a failed `assert.equal` prints both elements, which takes minutes.
void it("a tab key in a page moves the cursor from the chat box to the address bar, once for each key", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  try {
    // The tab shows before the desktop asks, as with Cmd+T in a page.
    const tabs = [blankPage("blank_4")];
    chat.focus();
    const fake = installBridge({ ...STATE, tabs });
    const { host } = await render();
    assert.ok(document.activeElement === chat);
    const ask = (turn: number) =>
      act(async () => fake.emit({ ...STATE, tabs, typeIn: { tabId: "blank_4", turn } }));
    await ask(1);
    assert.ok(document.activeElement === host.querySelector("input"));
    // The user goes back to the chat box: later states of the same key leave the cursor there.
    chat.focus();
    await ask(1);
    assert.ok(document.activeElement === chat);
    await ask(2);
    assert.ok(document.activeElement === host.querySelector("input"));
  } finally {
    chat.remove();
  }
});

void it("Cmd+T in a page moves the cursor to the new tab's address bar, and the web app's own new tab does not", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  try {
    const w = await renderSynced();
    chat.focus();
    await w.command({ type: "new" });
    assert.ok(document.activeElement === chat);
    await w.click(0);
    chat.focus();
    // The desktop app does this for a key in a page.
    await w.browser.command({ type: "new" });
    w.browser.askAddress();
    await w.calm();
    assert.deepEqual(w.at(), [2, 2]);
    assert.equal(document.activeElement?.tagName, "INPUT");
    chat.focus();
    await w.click(0);
    chat.focus();
    await w.click(2);
    assert.ok(document.activeElement === chat);
  } finally {
    chat.remove();
  }
});

void it("a tab key for another page leaves the cursor in the chat box", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  try {
    const tabs = [blankPage("blank_5"), page("other_5", "Other")];
    chat.focus();
    const fake = installBridge({ ...STATE, tabs });
    await render();
    await act(async () => fake.emit({ ...STATE, tabs, typeIn: { tabId: "other_5", turn: 1 } }));
    assert.ok(document.activeElement === chat);
  } finally {
    chat.remove();
  }
});

/** Type in the address bar, as the user does. */
const typeText = (input: HTMLInputElement, text: string) =>
  act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      text,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

/** The address bar of the tab in front. */
const barOf = (host: Element) => {
  const bars = [
    ...host.querySelectorAll<HTMLInputElement>(
      `input[aria-label="${msg("agent.browser.address")}"]`,
    ),
  ].filter((el) => !el.closest('[style*="display: none"]'));
  assert.equal(bars.length, 1);
  return bars[0]!;
};

void it("a new tab's address bar shows the page that loads, and only the user's own new tab takes the cursor", async (t) => {
  t.after(() => void (FakePage.slow = null));
  const w = await renderSynced();
  const cases: Array<[string, boolean, (b: typeof w.browser) => Promise<unknown>]> = [
    ["https://home.test/", true, (b) => b.command({ type: "new" })],
    ["https://link.test/", false, (b) => b.command({ type: "new", url: "https://link.test/" })],
    ["https://pop.test/", false, (b) => b.openPopup(b.activeTab().id, "https://pop.test/")],
    ["https://pop.test/", false, (b) => b.command({ type: "reopen" })],
  ];
  await w.browser.command({ type: "home", url: "https://home.test/" });
  for (const [url, cursor, start] of cases) {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    let arrive = () => {};
    FakePage.slow = new Promise((resolve) => (arrive = resolve));
    const started = start(w.browser);
    await w.calm();
    const bar = barOf(w.pane.host);
    assert.equal(bar.value, "");
    assert.ok((document.activeElement === bar) === cursor, url);
    FakePage.slow = null;
    arrive();
    await started;
    await w.calm();
    assert.ok(barOf(w.pane.host) === bar);
    assert.equal(bar.value, url);
    assert.ok((document.activeElement === bar) === cursor, url);
    // The next key replaces the whole address.
    if (cursor) assert.deepEqual([bar.selectionStart, bar.selectionEnd], [0, url.length]);
    if (url === "https://pop.test/" && w.pages().length === 4)
      await w.command({ type: "close", tabId: w.browser.activeTab().id });
  }
});

void it("the address bar follows each change of the page, with and without the cursor, until the user types", async () => {
  const at = (url: string, more: Record<string, unknown> = {}) => ({
    ...STATE,
    tabs: [page("follow_1", "Page", { url, active: true, ...more })],
  });
  const fake = installBridge(at("https://a.test/"));
  const { host } = await render();
  const bar = barOf(host);
  const steps: Array<[string, ReturnType<typeof at>, string]> = [
    ["a link that waits", at("https://a.test/", { loading: true }), "https://a.test/"],
    ["a link", at("https://b.test/"), "https://b.test/"],
    ["a redirect", at("https://b.test/end"), "https://b.test/end"],
    ["back", at("https://a.test/"), "https://a.test/"],
    ["a reload", at("https://a.test/", { loading: true }), "https://a.test/"],
    ["the agent", at("https://agent.test/", { agent: true }), "https://agent.test/"],
    ["a page that does not load", at("https://down.test/", { title: "" }), "https://down.test/"],
    ["a first page that does not load", at("about:blank", { title: "" }), ""],
  ];
  for (const cursor of [false, true]) {
    await act(async () => (cursor ? bar.focus() : bar.blur()));
    for (const [name, state, text] of steps) {
      await act(async () => fake.emit(state));
      assert.equal(bar.value, text, name);
    }
  }
  await typeText(bar, "my text");
  await act(async () => fake.emit(at("https://c.test/")));
  assert.equal(bar.value, "my text");
  // An emptied bar holds no text of the user.
  await typeText(bar, "");
  await act(async () => fake.emit(at("https://c.test/", { loading: true })));
  assert.equal(bar.value, "");
  await act(async () => fake.emit(at("https://d.test/")));
  assert.equal(bar.value, "https://d.test/");
  await typeText(bar, "my text");
  await act(async () => bar.blur());
  assert.equal(bar.value, "https://d.test/");
});

void it("each tab's address bar shows its own page after a tab change", async () => {
  const w = await renderSynced();
  await w.command({ type: "new", url: "https://two.test/" });
  const second = barOf(w.pane.host);
  await act(async () => second.focus());
  await typeText(second, "my text");
  await w.click(0);
  assert.equal(barOf(w.pane.host).value, "https://mine.test/");
  await w.click(1);
  assert.ok(barOf(w.pane.host) === second);
  assert.equal(second.value, "https://two.test/");
});

void it("with the import card open, a tab key moves the cursor at once, and the card's close moves it no more", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  const later = () => byText(document, "button", msg("agent.browser.card_later"));
  try {
    const tabs = [blankPage("blank_6")];
    chat.focus();
    const fake = installBridge({ ...STATE, tabs }, { prompt: true });
    const { host } = await render();
    await settle();
    assert.ok(later());
    assert.ok(document.activeElement === chat);
    await act(async () => fake.emit({ ...STATE, tabs, typeIn: { tabId: "blank_6", turn: 1 } }));
    assert.ok(document.activeElement === barOf(host));
    chat.focus();
    await act(async () => later().click());
    await settle();
    assert.equal(host.querySelector('[role="dialog"]'), null);
    assert.ok(document.activeElement === chat);
  } finally {
    chat.remove();
  }
});

void it("a tab key does not wait for a menu, and the menu's close moves the cursor no more", async () => {
  const menu = document.createElement("div");
  menu.setAttribute("data-radix-popper-content-wrapper", "");
  menu.innerHTML = '<div role="menu"></div>';
  document.body.append(menu);
  try {
    const tabs = [blankPage("blank_8")];
    installBridge({ ...STATE, tabs, typeIn: { tabId: "blank_8", turn: 1 } });
    const { host } = await render();
    await settle();
    const bar = barOf(host);
    assert.ok(document.activeElement === bar);
    await act(async () => bar.blur());
    await act(async () => menu.remove());
    await settle();
    assert.ok(document.activeElement === document.body);
  } finally {
    menu.remove();
  }
});

void it("a new tab under the import card uses its one chance for the cursor before the card closes", async () => {
  const chat = document.createElement("textarea");
  document.body.append(chat);
  try {
    chat.focus();
    installBridge({ ...STATE, tabs: [blankPage("blank_7")] }, { prompt: true });
    const { host } = await render();
    await settle();
    chat.blur();
    await act(async () => byText(host, "button", msg("agent.browser.card_later")).click());
    await settle();
    assert.equal(host.querySelector('[role="dialog"]'), null);
    assert.ok(document.activeElement === document.body);
  } finally {
    chat.remove();
  }
});

void it("a tab shows its site's icon, and the globe when there is none or it is broken", async () => {
  const icon = "data:image/png;base64,iVBORw0KGgo=";
  const other = "data:image/png;base64,iVBORw0KGgp=";
  const fake = installBridge({ ...STATE, tabs: [page("tab_1", "Docs", { active: true, icon })] });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  const props = { tab: { id: "t", kind: "browser", ref: "tab_1" }, ctx: { chatKey: "chat" } } as unknown as TabProps;
  await act(async () => root.render(<browserTab.Label {...props} />));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
  const show = (more: Record<string, unknown>) =>
    act(async () =>
      fake.emit({ ...STATE, tabs: [page("tab_1", "Docs", { active: true, ...more })] }),
    );
  const image = () => host.querySelector("img");
  assert.equal(image()?.getAttribute("src"), icon);
  assert.equal(host.querySelector("svg"), null);
  assert.equal(host.textContent, "Docs");

  await act(async () => void image()!.dispatchEvent(new dom.window.Event("error")));
  assert.equal(image(), null);
  assert.ok(host.querySelector("svg"));
  await show({ icon: other });
  assert.equal(image()?.getAttribute("src"), other);

  // An older desktop app sends no icon.
  await show({});
  assert.equal(image(), null);
  assert.ok(host.querySelector("svg"));

  await show({ icon, title: "about:blank", url: "about:blank" });
  assert.equal(image(), null);
  assert.equal(host.textContent, msg("artifacts.new_tab"));
});

void it("tells the Mac app the home page that Settings names, also an empty one", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const homes = (fake: Fake) => fake.sent.filter((c) => c.type === "home");
  try {
    const usual = installBridge();
    await render();
    assert.deepEqual(homes(usual), [{ type: "home", url: "" }]);
    await act(async () => setDevicePrefs({ browserHome: "https://start.test/" }));
    assert.deepEqual(homes(usual).at(-1), { type: "home", url: "https://start.test/" });

    const empty = installBridge({ ...STATE, tabs: [] });
    markFreshBrowserTab("t");
    await render();
    const order = empty.sent.map((c) => c.type);
    assert.ok(order.includes("new"), order.join());
    assert.ok(order.indexOf("home") < order.indexOf("new"), "the first tab has the home page too");
    await act(async () => setDevicePrefs({ browserHome: "" }));
    assert.deepEqual(homes(empty).at(-1), { type: "home", url: "" });

    // The desktop app keeps the last page. It can be old when the user cleared it with no browser open.
    const later = installBridge();
    await render();
    assert.deepEqual(homes(later), [{ type: "home", url: "" }]);
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});

void it("a chat link opens in the pane when Settings says so, else outside", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const { openInApp } = await import("@/shared/lib/in-app-links");
  const click = async () => {
    let stopped = false;
    const event = { defaultPrevented: false, preventDefault: () => (stopped = true) };
    await act(async () => openInApp(event as never, "https://docs.test/link"));
    await settle();
    return stopped;
  };
  const outside: string[] = [];
  const realOpen = dom.window.open;
  dom.window.open = ((url: string) => outside.push(url)) as never;
  let answer: { ok?: boolean; error?: string } = { ok: true };
  const commands: BrowserCommand[] = [];
  installBridge(STATE, {}, {
    command: async (command: BrowserCommand) => {
      commands.push(command);
      return answer;
    },
  });
  try {
    await renderPane();
    const links = () => commands.filter((c) => c.type === "new" && c.url).length;
    assert.equal(await click(), false, "default: the system browser");
    assert.equal(links(), 0);
    setDevicePrefs({ linkTarget: "app" });
    assert.equal(await click(), true);
    assert.equal(links(), 1);
    assert.deepEqual(outside, []);
    answer = { error: "too many tabs" };
    await click();
    assert.deepEqual(outside, ["https://docs.test/link"], "a refused link still opens");
  } finally {
    dom.window.open = realOpen;
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});

type Key = Parameters<typeof msg>[0];

/** The engine's answers for one test. A watch sends its first list and stays open. */
async function withEngine(
  run: (calls: Array<{ path: string; args: unknown[] }>) => Promise<void>,
  answer: (path: string) => { status: number; body: unknown },
) {
  const calls: Array<{ path: string; args: unknown[] }> = [];
  const real = globalThis.fetch;
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    const path = new URL(String(url)).pathname.split("/local/engine/")[1];
    if (!path) return new Promise(() => {});
    if (path === "status") return Response.json({ state: "ready" });
    calls.push({ path, args: (JSON.parse(String(init?.body)) as { args: unknown[] }).args });
    const { status, body } = answer(path);
    if (status !== 200 || path !== "v1/browser/watchServers") return Response.json(body, { status });
    return new Response(
      new ReadableStream({
        start(stream) {
          stream.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value: body })}\n`));
          init?.signal?.addEventListener("abort", () => stream.close());
        },
      }),
    );
  }) as typeof fetch;
  try {
    await run(calls);
  } finally {
    while (roots.length) await roots.pop()!();
    globalThis.fetch = real;
  }
}

const SERVERS = [
  { host: "localhost", port: 5173, url: "http://localhost:5173/", name: "vite", pid: 42 },
  { host: "localhost", port: 3000, url: "http://localhost:3000/", name: null, pid: null },
];

const submit = (host: Element) =>
  act(async () => {
    host
      .querySelector("form")!
      .dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });

const rowOf = (host: Element, text: string) =>
  [...host.querySelectorAll("li")].find((li) => li.textContent?.includes(text))!;

void it("the New tab page opens a local server, and stops only one that no owner stops", async () => {
  await withEngine(
    async (calls) => {
      const fake = installBridge({ ...STATE, tabs: [blankPage("blank_servers")] });
      const { host } = await render();
      await settle();
      const rows = [...host.querySelectorAll("li")];
      assert.deepEqual(
        rows.map((row) => row.querySelectorAll("button").length),
        [1, 2],
        "the smaller port is first, and a server without a process has no stop button",
      );
      await act(async () => rows[1]!.querySelectorAll("button")[0]!.click());
      assert.deepEqual(fake.commands.at(-1), { type: "navigate", url: "http://localhost:5173/" });
      await act(async () => rows[1]!.querySelectorAll("button")[1]!.click());
      await settle();
      assert.deepEqual(calls.at(-1), { path: "v1/browser/stopServer", args: [42, 5173] });
    },
    (path) => ({ status: 200, body: path.endsWith("watchServers") ? SERVERS : { result: null } }),
  );
});

void it("the New tab page says when the servers did not load, and reads them again", async () => {
  await withEngine(
    async (calls) => {
      installBridge({ ...STATE, tabs: [blankPage("blank_failed")] });
      const { host } = await render();
      await settle();
      assert.ok(host.textContent?.includes(msg("agent.browser.servers_failed" as Key)));
      assert.ok(!host.textContent?.includes("raw text"));
      await act(async () => byText(host, "button", msg("artifacts.retry")).click());
      await settle();
      assert.equal(calls.filter((c) => c.path.endsWith("watchServers")).length, 2);
    },
    () => ({ status: 500, body: { code: "internal", message: "raw text" } }),
  );
});

void it("an address goes to the recent pages, and words go to the chosen search engine", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  try {
    const fake = installBridge({ ...STATE, tabs: [blankPage("blank_recent")] });
    const { host } = await render();
    await typeText(barOf(host), "localhost:4000/a");
    await submit(host);
    assert.deepEqual(fake.commands.at(-1), { type: "navigate", url: "http://localhost:4000/a" });
    await act(async () => void setBrowserPrefs({ searchEngine: "google" }));
    await typeText(barOf(host), "center a div");
    await submit(host);
    assert.deepEqual(fake.commands.at(-1), {
      type: "navigate",
      url: "https://www.google.com/search?q=center%20a%20div",
    });
    const row = rowOf(host, "localhost:4000");
    assert.equal(host.querySelectorAll("li").length, 1, "a search is no recent page");
    await act(async () => row.querySelectorAll("button")[1]!.click());
    assert.equal(host.querySelectorAll("li").length, 0);
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

/** What a desktop app with the page tools has more than the older one. */
const TOOLS = { setDefaults: async () => {} };

// Its own page and tab: the pane remembers the pages that the tests above closed, and "t" as a new tab.
const TOOL_STATE = { ...STATE, tabs: [page("tools_1", "Docs", { active: true })] };

const openItem = async (host: Element, label: string) => {
  await openMore(host);
  await act(async () => byText(document, '[role="menuitem"]', label).click());
  await settle();
};

void it("the find bar follows the desktop app, searches, and does not open again after its close", async () => {
  const fake = installBridge(TOOL_STATE, {}, TOOLS);
  const { host, rerender } = await render(true, {}, "tools");
  await openItem(host, msg("shared.code_editor.find.open"));
  assert.deepEqual(fake.commands.at(-1), { type: "ask-find" });
  const asked = { ...TOOL_STATE, findIn: { tabId: "tools_1", turn: 7001 } };
  await act(async () => fake.emit(asked));
  const field = () =>
    host.querySelector<HTMLInputElement>(
      `input[aria-label="${msg("shared.code_editor.find.open")}"]`,
    );
  assert.ok(field());
  await typeText(field()!, "react");
  assert.deepEqual(fake.commands.at(-1), { type: "find", text: "react", forward: true });
  await act(async () => fake.emit({ ...asked, found: { at: 2, count: 5 } }));
  assert.match(host.querySelector('[role="search"]')!.textContent!, /2.*5/);
  await act(async () => button(host, msg("shared.code_editor.find.previous")).click());
  assert.deepEqual(fake.commands.at(-1), { type: "find", text: "react", forward: false });
  await act(async () => button(host, msg("shared.code_editor.find.close")).click());
  assert.equal(field(), null);
  assert.deepEqual(fake.commands.at(-1), { type: "find", text: "", forward: true });
  await rerender(false);
  await rerender(true);
  assert.equal(field(), null);
});

void it("a picked part of the page goes to the message box, and a cancelled one does not", async () => {
  const { useBrowserPicks } = await import("../lib/browser-picks");
  const taken: Array<{ files: File[]; text: string }> = [];
  function Box() {
    useBrowserPicks((files, text) => void taken.push({ files, text }));
    return null;
  }
  const box = createRoot(document.createElement("div"));
  await act(async () => box.render(<Box />));
  let answer: (part: unknown) => void = () => {};
  installBridge(TOOL_STATE, {}, {
    ...TOOLS,
    pick: () => new Promise((resolve) => (answer = resolve)),
    cancelPick: async () => answer(null),
  });
  const { host } = await render(true, {}, "tools");
  const hint = msg("agent.browser.pick_hint" as Key);
  await openItem(host, msg("agent.browser.pick" as Key));
  assert.ok(host.textContent?.includes(hint));
  const part = { selector: "#go", tag: "button", text: "Go", url: "https://docs.test/", title: "Docs" };
  await act(async () => answer({ ...part, image: btoa("png") }));
  assert.ok(!host.textContent?.includes(hint));
  assert.equal(taken.length, 1);
  assert.equal(taken[0]!.files[0]!.type, "image/png");
  await openItem(host, msg("agent.browser.pick" as Key));
  await act(async () => byText(host, "button", msg("shared.agent.cancel")).click());
  await settle();
  assert.ok(!host.textContent?.includes(hint));
  assert.equal(taken.length, 1);
  await act(async () => box.unmount());
});

void it("a part that the user picks after the chat closed does not go to the next message box", async () => {
  const { useBrowserPicks } = await import("../lib/browser-picks");
  const taken: string[] = [];
  function Box() {
    useBrowserPicks((_files, text) => void taken.push(text));
    return null;
  }
  const box = createRoot(document.createElement("div"));
  await act(async () => box.render(<Box />));
  let answer: (part: unknown) => void = () => {};
  let cancelled = 0;
  installBridge(TOOL_STATE, {}, {
    ...TOOLS,
    pick: () => new Promise((resolve) => (answer = resolve)),
    cancelPick: async () => void cancelled++,
  });
  const { host, unmount } = await render(true, {}, "tools");
  await openItem(host, msg("agent.browser.pick" as Key));
  await unmount();
  assert.equal(cancelled, 1);
  await act(async () => answer({ selector: "#go", tag: "button", text: "Go", url: "https://docs.test/", title: "Docs" }));
  assert.deepEqual(taken, []);
  await act(async () => box.unmount());
});

void it("a recorder that fails still gives the part that it has", async (t) => {
  const { recordPage } = await import("../lib/browser-recorder");
  type Listener = (event: unknown) => void;
  let send: Listener = () => {};
  let fail = () => {};
  class Recorder {
    static isTypeSupported = () => true;
    state = "inactive";
    ondataavailable: Listener = () => {};
    onstop: () => void = () => {};
    onerror: () => void = () => {};
    start() {
      this.state = "recording";
      // The order of the standard: inactive, error, the last data, stop.
      fail = () => {
        this.state = "inactive";
        this.onerror();
        this.ondataavailable({ data: new Blob(["video"]) });
        this.onstop();
      };
    }
  }
  class Picture {
    naturalWidth = 800;
    naturalHeight = 600;
    onload: () => void = () => {};
    set src(_: string) {
      this.onload();
    }
  }
  const canvas = dom.window.HTMLCanvasElement.prototype as unknown as Record<string, unknown>;
  const before = { MediaRecorder: globalThis.MediaRecorder, Image: globalThis.Image };
  Object.assign(globalThis, { MediaRecorder: Recorder, Image: Picture });
  canvas.captureStream = () => ({});
  t.mock.method(dom.window.HTMLCanvasElement.prototype, "getContext", () => ({ drawImage() {} }));
  try {
    const video = recordPage(
      {
        record: async ({ on }: { on: boolean }) => (on ? { tabId: "tools_1" } : {}),
        onRecording: (listener: Listener) => {
          send = listener;
          return () => {};
        },
      } as never,
      { rate: 10, keys: false, mouse: false },
    );
    await settle();
    send({ type: "frame", data: "AAAA", width: 800 });
    fail();
    assert.equal((await video)?.size, 5);
  } finally {
    delete canvas.captureStream;
    Object.assign(globalThis, before);
  }
});

void it("a recording starts, shows its stop button, and saves one video", async (t) => {
  type Listener = (event: unknown) => void;
  const asked: unknown[] = [];
  const saved: string[] = [];
  let send: Listener = () => {};
  class Recorder {
    static isTypeSupported = () => true;
    state = "inactive";
    ondataavailable: Listener = () => {};
    onstop: () => void = () => {};
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      this.ondataavailable({ data: new Blob(["video"]) });
      this.onstop();
    }
  }
  class Picture {
    naturalWidth = 801;
    naturalHeight = 600;
    onload: () => void = () => {};
    set src(_: string) {
      this.onload();
    }
  }
  const canvas = dom.window.HTMLCanvasElement.prototype as unknown as Record<string, unknown>;
  const before = { MediaRecorder: globalThis.MediaRecorder, Image: globalThis.Image };
  const { createObjectURL, revokeObjectURL } = URL;
  Object.assign(globalThis, {
    MediaRecorder: Recorder,
    Image: Picture,
    HTMLCanvasElement: dom.window.HTMLCanvasElement,
  });
  Object.assign(URL, { createObjectURL: () => "blob:video", revokeObjectURL: () => {} });
  canvas.captureStream = () => ({});
  t.mock.method(dom.window.HTMLCanvasElement.prototype, "getContext", () => ({ drawImage() {} }));
  t.mock.method(
    dom.window.HTMLAnchorElement.prototype,
    "click",
    function (this: HTMLAnchorElement) {
      saved.push(this.download);
    },
  );
  try {
    installBridge(TOOL_STATE, {}, {
      ...TOOLS,
      record: async (options: { on: boolean }) => {
        asked.push(options);
        return options.on ? { tabId: "tools_1" } : {};
      },
      onRecording: (listener: Listener) => {
        send = listener;
        return () => {};
      },
    });
    const { host } = await render(true, {}, "tools");
    await openItem(host, msg("agent.browser.record" as Key));
    assert.deepEqual(asked, [{ on: true, keys: false, mouse: false }]);
    await act(async () => send({ type: "frame", data: "AAAA", width: 800 }));
    await act(async () => button(host, msg("agent.browser.record_stop" as Key)).click());
    await settle();
    assert.equal(saved.length, 1);
    assert.match(saved[0]!, /^browser-.*\.webm$/);
    assert.deepEqual(asked.at(-1), { on: false, keys: false, mouse: false });
    assert.equal(
      host.querySelector(`button[aria-label="${msg("agent.browser.record_stop" as Key)}"]`),
      null,
    );
  } finally {
    delete canvas.captureStream;
    Object.assign(globalThis, before);
    Object.assign(URL, { createObjectURL, revokeObjectURL });
  }
});

void it("a new tab in a profile names the profile to the desktop app", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  setBrowserPrefs({ profiles: [{ id: "work", name: "Work" }] });
  try {
    const fake = installBridge(TOOL_STATE, {}, TOOLS);
    const { host } = await render(true, {}, "tools");
    const item = await openSub(host, msg("agent.browser.new_in_profile" as Key));
    await act(async () => item("Work").click());
    assert.deepEqual(fake.commands.at(-1), { type: "new", profile: "work" });
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

/** The small window over a chat, with the agent's page active. */
async function renderFloat(
  chat: string,
  more: Record<string, unknown> = TOOLS,
  start: Partial<BrowserPage> = {},
) {
  const { FloatingBrowser } = await import("../components/FloatingBrowser");
  const { resetFloat } = await import("../lib/browser-float");
  resetFloat();
  const agents = page("a1", "Agent page", { agent: true, active: true, chat: "chat-1", ...start });
  const fake = installBridge({ ...STATE, tabs: [agents] }, {}, more);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const opened: number[] = [];
  await act(async () =>
    root.render(
      <TooltipProvider>
        <FloatingBrowser chatId={chat} onOpenTab={() => opened.push(1)} />
      </TooltipProvider>,
    ),
  );
  await settle();
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  const box = () =>
    document.querySelector<HTMLElement>(
      `section[aria-label="${msg("agent.browser.floating" as Key)}"]`,
    );
  return { fake, box, opened };
}

void it("the small window shows only the page of this chat's agent, moves, opens the tab and closes", async () => {
  assert.equal((await renderFloat("chat-2")).box(), null);
  const { box, opened } = await renderFloat("chat-1");
  assert.ok(box()?.textContent?.includes("Agent page"));
  const left = parseInt(box()!.style.left);
  await act(async () => {
    box()!
      .querySelector('[role="group"]')!
      .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
  });
  assert.equal(parseInt(box()!.style.left), left - 16);
  const [toTab, close] = [...box()!.querySelectorAll("button")];
  await act(async () => toTab!.click());
  assert.equal(opened.length, 1);
  await act(async () => close!.click());
  assert.equal(box(), null);
});

void it("no small window shows for an older desktop app or when Settings turns it off", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  assert.equal((await renderFloat("chat-1", {})).box(), null);
  setBrowserPrefs({ floatingPreview: false });
  try {
    assert.equal((await renderFloat("chat-1")).box(), null);
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

void it("a page that the agent itself asks to show floats also when Settings turns the small window off", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  const { paneShows, paneHides } = await import("../lib/browser-float");
  setBrowserPrefs({ floatingPreview: false });
  try {
    const { fake, box } = await renderFloat("chat-1");
    const show = (asked: number, chat = "chat-1") =>
      act(async () =>
        fake.emit({
          ...STATE,
          tabs: [page("a1", "Agent page", { agent: true, active: true, chat, asked })],
        }),
      );
    const close = () => act(async () => [...box()!.querySelectorAll("button")][1]!.click());
    assert.equal(box(), null);
    await show(1, "chat-2");
    assert.equal(box(), null);
    await show(1);
    assert.ok(box());
    await close();
    // The same request again changes nothing, and a new one shows the page again.
    await show(1);
    assert.equal(box(), null);
    await show(2);
    assert.ok(box());
    // The user sees the page in the side pane, so the end of the pane does not float it.
    await act(async () => paneShows("a1"));
    assert.equal(box(), null);
    await act(async () => paneHides({ tabId: "a1", chat: "chat-1" }));
    assert.equal(box(), null);
    await show(3);
    assert.ok(box());
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

void it("a reload of the app does not float a page that the agent asked to show before", async () => {
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  setBrowserPrefs({ floatingPreview: false });
  try {
    const { fake, box } = await renderFloat("chat-1", TOOLS, { asked: 7 });
    assert.equal(box(), null);
    await act(async () =>
      fake.emit({
        ...STATE,
        tabs: [page("a1", "Agent page", { agent: true, active: true, chat: "chat-1", asked: 8 })],
      }),
    );
    assert.ok(box());
  } finally {
    await act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

void it("the desktop app gets the texts of its page questions without an open chat", async () => {
  const { BrowserPrefsHost } = await import("./browser-prefs-host");
  const sent: Array<Record<string, Record<string, string>>> = [];
  installBridge(TOOL_STATE, {}, { setTexts: async (texts: never) => void sent.push(texts) });
  const root = createRoot(document.createElement("div"));
  roots.push(async () => act(async () => root.unmount()));
  await act(async () => root.render(<BrowserPrefsHost />));
  assert.equal(sent.length, 1);
  assert.equal(sent[0]!.certificate!.trust, msg("agent.browser.cert_trust" as Key));
  assert.equal(sent[0]!.leave!.stay, msg("agent.browser.leave_stay" as Key));
});

void it("the user's keys for a page go to the desktop app, and work in the bar of the tab too", async () => {
  const { BrowserPrefsHost } = await import("./browser-prefs-host");
  const { setKeyRules } = await import("@/shared/lib/key-rules");
  const sent: unknown[] = [];
  installBridge(TOOL_STATE, {}, { setKeys: async (keys: unknown) => void sent.push(keys) });
  const root = createRoot(document.createElement("div"));
  roots.push(async () => act(async () => root.unmount()));
  try {
    await act(async () => root.render(<BrowserPrefsHost />));
    await act(async () => setKeyRules([{ command: "preview.refresh", key: "mod+e" }]));
    assert.deepEqual(sent, [null, [{ command: "preview.refresh", key: "mod+e" }]]);
  } finally {
    await act(async () => setKeyRules(null));
  }
});

void it("the browser settings go to the desktop app and to the engine, again after a change", async () => {
  const { BrowserPrefsHost } = await import("./browser-prefs-host");
  const { setBrowserPrefs, DEFAULT_BROWSER_PREFS } = await import("@/shared/lib/browser-prefs");
  const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const defaults: unknown[] = [];
  installBridge(TOOL_STATE, {}, { setDefaults: async (next: unknown) => void defaults.push(next) });
  try {
    await withEngine(
      async (calls) => {
        const root = createRoot(document.createElement("div"));
        roots.push(async () => act(async () => root.unmount()));
        await act(async () => root.render(<BrowserPrefsHost />));
        await settle();
        const start = { profile: "default", zoom: 1, colorScheme: "system", viewport: null };
        assert.deepEqual(defaults, [start]);
        await act(async () =>
          void setBrowserPrefs({
            profiles: [{ id: "work", name: "Work" }],
            defaultProfile: "work",
            viewport: "phone",
            recordingRate: 60,
          }),
        );
        await settle();
        assert.deepEqual(defaults.at(-1), {
          ...start,
          profile: "work",
          viewport: { width: 390, height: 844 },
        });
        const { path, args } = calls.at(-1)!;
        const report = args[0] as { profiles: Array<{ id: string }> };
        assert.equal(path, "v1/browser/report");
        assert.deepEqual(
          { ...report, profiles: report.profiles.map((p) => p.id) },
          {
            profiles: ["default", "work", "incognito"],
            defaultProfileId: "work",
            recordingFrameRate: 60,
            linkTarget: "system",
          },
        );
        await act(async () => setDevicePrefs({ linkTarget: "app" }));
        await settle();
        assert.equal((calls.at(-1)!.args[0] as { linkTarget: string }).linkTarget, "app");
      },
      () => ({ status: 200, body: { result: null } }),
    );
  } finally {
    await act(async () => {
      setBrowserPrefs(DEFAULT_BROWSER_PREFS);
      setDevicePrefs({ linkTarget: "system" });
    });
  }
});

void it("a policy without cookie import turns the menu item off and shows no import card", async () => {
  const policy = {
    organization: "Acme",
    supportUrl: null,
    values: {},
    limits: { browserCookieImport: false },
    lockedSettings: [],
  };
  await withEngine(
    async () => {
      installBridge(STATE, { prompt: true });
      const { host } = await render();
      await settle();
      await settle();
      assert.equal(document.body.textContent!.includes(msg("agent.browser.card_title")), false);
      await openMore(host);
      const denial = msg("managed_policy.cookie_import", { organization: "Acme" });
      assert.ok(byText(document, '[role="menuitem"]', denial).hasAttribute("data-disabled"));
      const rows = [...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent);
      assert.ok(!rows.includes(msg("agent.browser.menu_import")));
    },
    (path) => ({ status: 200, body: path.endsWith("watchServers") ? [] : { result: policy } }),
  );
});
