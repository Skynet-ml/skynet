/*
 * The Browser tab in a window without the desktop app, in jsdom, with a fake engine: no browser starts here.
 * node --test cannot load .tsx, so a jiti child runs it. To run it by hand from frontend/:
 * NODE_OPTIONS="--require $PWD/scripts/test-preload.cjs" JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { BrowserPage } from "@/features/local-engine/types";

import type { TabProps } from "./registry";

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
  FileReader: dom.window.FileReader,
  HTMLCanvasElement: dom.window.HTMLCanvasElement,
  createImageBitmap: async () => ({ width: 800, height: 400, close() {} }),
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
// jsdom has no layout and no pictures, so each box has one fixed place and the canvas draws nothing.
dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ left: 0, top: 0, width: 800, height: 400 }) as DOMRect;
let drawn = 0;
dom.window.HTMLCanvasElement.prototype.getContext = (() => ({ drawImage: () => void (drawn += 1) })) as never;
dom.window.HTMLElement.prototype.scrollIntoView = () => {};

const { createRoot } = await import("react-dom/client");
const { browserTab, markFreshBrowserTab } = await import("./browser-tab");
const { watchEngineChats } = await import("@/features/local-engine");
const { noteEngineChat } = await import("@/features/local-engine/lib/chats");
const { openInApp } = await import("@/shared/lib/in-app-links");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { PaneHost } = await import("../components/PaneHost");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");

const PAGE: BrowserPage = {
  id: "page-1",
  url: "https://docs.test/start",
  title: "Docs",
  state: "ready",
  canGoBack: true,
  canGoForward: false,
  size: null,
  colorScheme: "system",
  zoom: 1,
};
const MINE = { type: "control", canOperate: true, controller: "you", dialog: null };
const FRAME = { type: "frame", id: 7, data: btoa("picture") };

const settle = (ms = 20) => act(async () => new Promise<void>((resolve) => setTimeout(resolve, ms)));

/** The engine behind the backend. `scripts/test-watch-fetch.cjs` puts its watches on one connection. */
class Engine {
  pages: BrowserPage[] = [];
  calls: Array<[string, ...unknown[]]> = [];
  replies: object[] = [];
  answers: Record<string, unknown> = {};
  private lists = new Set<ReadableStreamDefaultController<Uint8Array>>();
  private view: ReadableStreamDefaultController<Uint8Array> | null = null;

  private stream(start: (to: ReadableStreamDefaultController<Uint8Array>) => void) {
    return new Response(new ReadableStream<Uint8Array>({ start }));
  }
  private line(to: ReadableStreamDefaultController<Uint8Array> | null, line: object) {
    to?.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`));
  }
  async change(pages: BrowserPage[]) {
    this.pages = pages;
    for (const list of this.lists) this.line(list, { type: "value", value: pages });
    await settle();
  }
  async show(...events: object[]) {
    for (const value of events) this.line(this.view, { type: "value", value });
    await settle();
  }
  called(name: string) {
    return this.calls.filter(([own]) => own === name).map(([, ...args]) => args);
  }
  take() {
    return this.replies.splice(0);
  }
  fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const name = String(input).split("/local/engine/")[1]?.replace(/^v1\//, "");
    // The pane also reads the lists of jobs and runs from the cloud.
    if (!name) return Response.json(/jobs|runs/.test(String(input)) ? [] : {});
    if (name === "status") return Response.json({ state: "ready", message: null });
    const body = JSON.parse(String(init?.body ?? "{}")) as { args: unknown[] };
    if (name === "threads/watch") return this.stream((to) => this.line(to, { type: "value", value: [{ id: "chat-1" }] }));
    if (name === "browser/watchPages")
      return this.stream((to) => {
        this.lists.add(to);
        init?.signal?.addEventListener("abort", () => this.lists.delete(to));
        this.line(to, { type: "value", value: this.pages });
      });
    if (name === "browser/openView") {
      this.calls.push([name, ...body.args]);
      return this.stream((to) => {
        this.view = to;
        this.line(to, { type: "session", id: "s1" });
      });
    }
    if (name === "sessions/s1/reply") this.replies.push(body.args[0] as object);
    else this.calls.push([name, ...(body.args ?? [])]);
    // The engine has the page in its list before it answers.
    if (name === "browser/openPage" && this.answers[name]) this.pages = [...this.pages, this.answers[name] as BrowserPage];
    return Response.json({ result: this.answers[name] ?? null });
  };
}

interface Log {
  opened: unknown[][];
  closed: string[];
  ref: () => string | null;
  onRef: (ref: string | null) => void;
}
let unmount = async () => {};
afterEach(async () => {
  await unmount();
  dom.window.localStorage.clear();
  Reflect.deleteProperty(window, "skynetDesktop");
});
after(() => dom.window.close());

function Tab({ chat, start, log }: { chat: string; start: string | null; log: Log }) {
  const [ref, setRef] = React.useState(start);
  React.useEffect(() => log.onRef(ref), [log, ref]);
  const ctx = {
    chatKey: chat,
    shown: true,
    setTabRef: (_id: string, next: string | null) => setRef(next),
    tabRefs: () => [ref],
    openTab: (...args: unknown[]) => void log.opened.push(args),
    closeTab: (id: string) => void log.closed.push(id),
  };
  const props = { active: true, ctx, tab: { id: "t", kind: "browser", ref } } as unknown as TabProps;
  return <browserTab.Body {...props} />;
}

async function mount(engine: Engine, { chat = "chat-1", start = null as string | null } = {}) {
  globalThis.fetch = engine.fetch as typeof fetch;
  // The sidebar follows the chats of the engine for the whole window.
  const stop = watchEngineChats(() => {});
  noteEngineChat({ id: "chat-1", title: "" } as never);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  let shown: string | null = null;
  const log: Log = { opened: [], closed: [], ref: () => shown, onRef: (ref) => void (shown = ref) };
  await act(async () =>
    root.render(
      <TooltipProvider>
        <Tab chat={chat} start={start} log={log} />
      </TooltipProvider>,
    ),
  );
  unmount = async () => {
    unmount = async () => {};
    await act(async () => root.unmount());
    stop();
    host.remove();
  };
  await settle();
  return { host, log };
}

/** A page on the screen that the user controls. */
async function open(engine = new Engine(), page = PAGE) {
  engine.pages = [page];
  const view = await mount(engine);
  await engine.show({ type: "viewport", width: 1600, height: 800 }, MINE, FRAME);
  engine.take();
  return { engine, ...view };
}

const named = <T extends HTMLElement>(label: string) => {
  const found = document.querySelector<T>(`[aria-label="${label}"]`);
  assert.ok(found, `no "${label}"`);
  return found;
};
const press = async (text: string, role = "button") => {
  const found = [...document.querySelectorAll<HTMLElement>(role)].find(
    (each) => each.textContent === text || each.getAttribute("aria-label") === text,
  );
  assert.ok(found, `no ${role} "${text}"`);
  await act(async () => found.click());
  await settle();
};
const choose = async (...path: string[]) => {
  await act(async () =>
    void named(msg("agent.browser.more")).dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })),
  );
  await settle();
  for (const [at, text] of path.entries()) {
    const row = [...document.querySelectorAll<HTMLElement>('[role^="menuitem"]')].find((each) => each.textContent?.startsWith(text));
    assert.ok(row, `no item "${text}"`);
    await act(async () =>
      at < path.length - 1
        ? void row.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }))
        : row.click(),
    );
    await settle();
  }
};
const write = async (field: HTMLInputElement, value: string) => {
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};
const point = (type: string, x: number, y: number) => {
  const event = new dom.window.MouseEvent(type, { bubbles: true, clientX: x, clientY: y, button: 0, buttons: type === "pointerup" ? 0 : 1 });
  Object.assign(event, { pointerId: 1, pointerType: "mouse", isPrimary: true });
  return act(async () => void document.querySelector("canvas")!.dispatchEvent(event));
};
const shows = (text: string) => assert.ok(document.body.textContent!.includes(text), `no text "${text}"`);

void it("the empty tab says what the first page downloads, and starts nothing before the user opens one", async () => {
  const engine = new Engine();
  const { log } = await mount(engine);
  shows(msg("agent.browser.first_download"));
  assert.deepEqual(engine.calls.filter(([name]) => name.startsWith("browser/open")), []);

  engine.answers["browser/openPage"] = PAGE;
  const address = document.querySelector<HTMLInputElement>("form input")!;
  await write(address, "docs.test/start");
  await act(async () => address.form!.requestSubmit());
  await settle();
  assert.deepEqual(engine.called("browser/openPage"), [
    [{ chatId: "chat-1", url: "https://docs.test/start", size: null, colorScheme: "system", zoom: 1 }],
  ]);
  assert.equal(log.ref(), "page-1");
  await engine.change([PAGE]);
  assert.deepEqual(log.closed, []);
  const [view] = engine.called("browser/openView")[0] as [object];
  assert.deepEqual(view, { chatId: "chat-1", pageId: "page-1", width: 800, height: 400 });
});

void it("draws each picture, asks for the next one, and sends the pointer and the keys", async () => {
  const before = drawn;
  const engine = new Engine();
  engine.pages = [PAGE];
  await mount(engine);
  await engine.show({ type: "viewport", width: 1600, height: 800 }, MINE, FRAME);
  assert.equal(drawn, before + 1);
  const first = engine.take();
  assert.ok(first.some((each) => JSON.stringify(each) === JSON.stringify({ type: "seen", id: 7 })));
  assert.ok(first.some((each) => JSON.stringify(each) === JSON.stringify({ type: "resize", width: 800, height: 400 })));

  await point("pointerdown", 100, 50);
  await point("pointerup", 100, 50);
  const field = named<HTMLTextAreaElement>(msg("agent.browser.page_keys"));
  assert.equal(document.activeElement, field);
  await act(async () =>
    void field.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "a", code: "KeyA", keyCode: 65, bubbles: true })),
  );
  await settle();
  assert.deepEqual(
    engine.take().map((each) => {
      const { type, action, x, y, key } = each as Record<string, unknown>;
      return [type, action, x ?? key, y];
    }),
    [["mouse", "down", 200, 100], ["mouse", "up", 200, 100], ["key", "down", "a", undefined]],
  );
});

void it("while the agent controls the page, the user can only take over", async () => {
  const { engine } = await open();
  await engine.show({ ...MINE, controller: "agent" }, { type: "pointer", phase: "click", x: 800, y: 400, sequence: 1 });
  shows(msg("agent.browser.using_tab"));
  const mark = document.querySelector<HTMLElement>("[data-agent-pointer]")!;
  assert.deepEqual([mark.style.left, mark.style.top], ["50%", "50%"]);
  assert.ok(named<HTMLButtonElement>(msg("agent.browser.reload")).disabled);
  await point("pointerdown", 100, 50);
  await settle();
  assert.deepEqual(engine.take(), []);
  await press(msg("agent.browser.take_over"));
  assert.deepEqual(engine.take(), [{ type: "takeControl" }]);
});

void it("the buttons steer the page, and a page that nobody controls comes under control first", async () => {
  const { engine } = await open();
  await press(msg("agent.browser.back"));
  assert.ok(named<HTMLButtonElement>(msg("agent.browser.forward")).disabled);
  assert.deepEqual(engine.take(), [{ type: "history", delta: -1 }]);
  await press(msg("agent.browser.release_control"));
  await engine.show({ ...MINE, controller: "unclaimed" });
  engine.take();
  await press(msg("agent.browser.reload"));
  assert.deepEqual(engine.take(), [{ type: "takeControl" }, { type: "reload" }]);
});

void it("the menu changes the zoom, the size and the colours of the page, and deletes its data after a question", async () => {
  const { engine } = await open();
  await choose(msg("agent.browser.zoom"), "150%");
  await choose(msg("agent.browser.page_size"), msg("agent.browser.page_size.phone"));
  await choose(msg("agent.browser.color_scheme"), msg("settings.account.theme.dark"));
  await choose(msg("agent.browser.hard_reload"));
  const size = engine.called("browser/resizePage")[0]!;
  assert.deepEqual(size.slice(0, 2), ["chat-1", "page-1"]);
  assert.ok((size[2] as { width: number }).width < 500);
  assert.deepEqual(engine.called("browser/adjustPage"), [
    ["chat-1", "page-1", { zoom: 1.5 }],
    ["chat-1", "page-1", { colorScheme: "dark" }],
    ["chat-1", "page-1", { hardReload: true }],
  ]);
  engine.calls = [];
  await choose(msg("agent.browser.menu_clear"));
  assert.deepEqual(engine.called("browser/adjustPage"), []);
  await press(msg("agent.browser.clear_confirm"));
  assert.deepEqual(engine.called("browser/adjustPage").map((args) => args[2]), [{ clear: "cookies" }, { clear: "cache" }]);
});

void it("answers a site that asks for a name and a password", async () => {
  const { engine } = await open();
  const dialog = { dialogId: "d1", type: "prompt", message: "docs.test", authChallengeId: "a1" };
  await engine.show({ ...MINE, dialog });
  shows(msg("agent.browser.page_sign_in"));
  await write(named(msg("agent.browser.page_user")), "someone");
  await write(named(msg("agent.browser.page_password")), "made-up");
  await press(msg("agent.browser.page_ok"));
  const [answer] = engine.take() as Array<Record<string, unknown>>;
  assert.deepEqual(
    [answer!.type, answer!.dialogId, answer!.accept, answer!.authChallengeId, answer!.username, answer!.password],
    ["dialog", "d1", true, "a1", "someone", "made-up"],
  );
  await engine.show(MINE);
  assert.equal(document.querySelector('[role="alertdialog"]'), null);
});

void it("shows the list of a field, and gives the page the user's files", async () => {
  const { engine } = await open();
  const options = [{ label: "One", disabled: false }, { label: "Two", disabled: false }];
  await engine.show({ type: "selectMenu", id: "m1", options, selectedIndex: 0, x: 0, y: 0, width: 200, height: 20 });
  await press("Two", '[role="option"]');
  assert.deepEqual(engine.take(), [{ type: "selectMenu", id: "m1", index: 1 }]);
  assert.equal(document.querySelector('[role="listbox"]'), null);

  await engine.show({ type: "fileChooser", id: "f1", multiple: false, accept: "" });
  shows(msg("agent.browser.page_files"));
  const field = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(field, "files", { value: [new dom.window.File(["hi"], "a.txt", { type: "text/plain" })] });
  await act(async () => void field.dispatchEvent(new dom.window.Event("change", { bubbles: true })));
  await settle(60);
  assert.deepEqual(engine.called("browser/sendFiles"), [
    [{ chatId: "chat-1", pageId: "page-1", chooserId: "f1", attachments: [{ name: "a.txt", mimeType: "text/plain", data: btoa("hi") }] }],
  ]);
  assert.equal(document.querySelector('[role="dialog"]'), null);
});

void it("a page that the agent opened gets a tab, and a page that closed takes its tab with it", async () => {
  const { engine, log } = await open();
  await engine.change([PAGE, { ...PAGE, id: "page-2" }]);
  assert.deepEqual(log.opened, [["browser", "page-2", true]]);
  await engine.change([{ ...PAGE, id: "page-2" }]);
  assert.deepEqual(log.closed, ["t"]);
});

void it("a tab that the user just opened stays empty and takes no page", async () => {
  const engine = new Engine();
  engine.pages = [PAGE];
  markFreshBrowserTab("t");
  const { log } = await mount(engine);
  assert.equal(log.ref(), null);
  assert.deepEqual(log.opened, [["browser", "page-1", true]]);
});

void it("closing the tab closes its page in the engine", async () => {
  const { engine } = await open();
  browserTab.onClose!({ id: "t", kind: "browser", ref: "page-1" } as never, { chatKey: "chat-1" } as never);
  await settle();
  assert.deepEqual(engine.called("browser/closePage"), [["chat-1", "page-1"]]);
});

void it("says why the browser cannot start, and starts again only when the user asks", async () => {
  const { engine } = await open();
  await engine.show({ type: "ended", reason: "setup", need: "libraries", command: "install-libraries" });
  shows(msg("agent.browser.setup_libraries"));
  shows("install-libraries");
  assert.equal(engine.called("browser/openView").length, 1);
  await press(msg("artifacts.retry"));
  assert.equal(engine.called("browser/openView").length, 2);
  await engine.show({ type: "ended", reason: "unavailable", message: "Downloading: 40%" });
  shows("Downloading: 40%");
});

const FILE = { type: "download", id: "d1", fileName: "rows.csv", sizeBytes: 3 };
const offered = () => document.body.textContent!.includes("rows.csv");

void it("keeps a download until the user saves or dismisses it, also when the view starts again", async () => {
  const { engine } = await open();
  await engine.show(FILE, { type: "ended", reason: "disconnected" });
  await press(msg("artifacts.retry"));
  assert.equal(engine.called("browser/openView").length, 2);
  assert.ok(offered(), "after a new start of the view");
  await unmount();
  await mount(engine);
  assert.ok(offered(), "after the tab was away");
  await press(msg("agent.browser.page_dismiss"));
  assert.ok(!offered());
  await unmount();
  await mount(engine);
  assert.ok(!offered(), "a dismissed download stays away");
});

void it("the downloads of a page go with the page", async () => {
  const { engine, log } = await open();
  await engine.show(FILE);
  assert.ok(offered());
  await engine.change([]);
  assert.deepEqual(log.closed, ["t"]);
  await unmount();
  await open(engine);
  assert.ok(!offered());
});

void it("a copied text shows only for the page it came from, and only the newest one", async () => {
  const writes: Array<PromiseWithResolvers<void> & { text: string }> = [];
  const clipboard = { writeText: (text: string) => (writes.push({ ...Promise.withResolvers<void>(), text }), writes.at(-1)!.promise) };
  Object.defineProperty(dom.window.navigator, "clipboard", { configurable: true, value: clipboard });
  const refuse = async (at: number) => {
    writes[at]!.reject(new Error("no"));
    await settle();
  };
  try {
    const { engine } = await open();
    await engine.show({ type: "clipboard", text: "first" }, { type: "clipboard", text: "second" });
    await refuse(1);
    await refuse(0);
    await press(msg("agent.browser.page_copy"));
    assert.equal(writes[2]!.text, "second");
    writes[2]!.resolve();
    await settle();

    await engine.show({ type: "clipboard", text: "third" }, { type: "ended", reason: "disconnected" });
    await press(msg("artifacts.retry"));
    await refuse(3);
    assert.ok(!document.body.textContent!.includes(msg("agent.browser.page_copied")));
  } finally {
    Reflect.deleteProperty(dom.window.navigator, "clipboard");
  }
});

void it("a page that closes before a list has it gives the empty tab back", async () => {
  const engine = new Engine();
  const { log } = await mount(engine);
  const answer = Promise.withResolvers<Response>();
  const real = engine.fetch;
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith("browser/openPage") ? answer.promise : real(input, init)) as typeof fetch;
  const address = document.querySelector<HTMLInputElement>("form input")!;
  await write(address, "docs.test/start");
  await act(async () => address.form!.requestSubmit());
  await settle();
  answer.resolve(Response.json({ result: PAGE }));
  await settle();
  assert.equal(log.ref(), null);
  assert.deepEqual(log.closed, []);
  shows(msg("agent.browser.first_download"));
});

void it("a chat that the engine does not hold has no browser here", async () => {
  const engine = new Engine();
  engine.pages = [PAGE];
  await mount(engine, { chat: "cloud-chat" });
  shows(msg("agent.browser.unavailable"));
  assert.deepEqual(engine.calls, []);
});

/** The desktop app, with the engine in `running`. Each use of its own pages is in `used`. */
function desktop(running: string | null) {
  const used: string[] = [];
  const state = { tabs: [], canGoBack: false, canGoForward: false, driving: null, typeIn: null };
  const note = (name: string, answer: unknown) => async () => {
    used.push(name);
    return answer;
  };
  const browser = {
    state: async () => state,
    onChanged: () => () => {},
    setBounds: note("setBounds", undefined),
    command: note("command", { ok: true }),
    importInfo: async () => ({ sources: [], sites: [] }),
  };
  Object.assign(window, { skynetDesktop: { browser, wslEngine: { state: async () => ({ running }) } } });
  return used;
}

void it("the desktop app shows the engine's own page while the engine runs in WSL, and not one of its own", async () => {
  const used = desktop("Ubuntu");
  const { engine } = await open();
  assert.equal(engine.called("browser/openView").length, 1);
  assert.ok(document.querySelector("canvas"));
  assert.deepEqual(used, []);
});

void it("closing the tab in WSL closes the page of the engine", async () => {
  const used = desktop("Ubuntu");
  const { engine } = await open();
  browserTab.onClose?.({ id: "t", kind: "browser", ref: "page-1" } as never, { chatKey: "chat-1" } as never);
  await settle();
  assert.deepEqual(engine.called("browser/closePage"), [["chat-1", "page-1"]]);
  assert.deepEqual(used, []);
});

void it("the desktop app keeps its own pages for an engine in Windows and for a chat of another agent", async () => {
  for (const [running, chat] of [
    [null, "chat-1"],
    ["Ubuntu", "other"],
  ] as const) {
    desktop(running);
    const engine = new Engine();
    engine.pages = [PAGE];
    await mount(engine, { chat });
    assert.equal(engine.called("browser/openView").length, 0);
    assert.equal(document.querySelector("canvas"), null);
    await unmount();
  }
});

void it("a link opens in the engine's browser in WSL, and outside while no page shows that the browser is there", async () => {
  const used = desktop("Ubuntu");
  const engine = new Engine();
  engine.pages = [PAGE];
  await mount(engine);
  setDevicePrefs({ linkTarget: "app" });
  const opened: unknown[] = [];
  window.open = ((url: string) => void opened.push(url)) as never;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () =>
    root.render(
      <TooltipProvider>
        <PaneHost changes={null} chatKey="chat-1" conversationId="chat-1" />
      </TooltipProvider>,
    ),
  );
  await settle();
  const click = async () => {
    const event = { button: 0, defaultPrevented: false, preventDefault() {}, stopPropagation() {} };
    await act(async () => openInApp(event as never, "https://docs.test/next"));
    await settle();
  };
  try {
    engine.answers["browser/openPage"] = { ...PAGE, id: "page-2", url: "https://docs.test/next" };
    await click();
    assert.equal((engine.called("browser/openPage")[0]?.[0] as { url: string }).url, "https://docs.test/next");
    assert.deepEqual(opened, []);
    assert.ok(host.querySelector("[data-browser-pane]"), "the Browser tab is in front");

    engine.calls = [];
    await engine.change([]);
    await click();
    assert.deepEqual(engine.called("browser/openPage"), []);
    assert.deepEqual(opened, ["https://docs.test/next"]);
    assert.deepEqual(used, []);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
