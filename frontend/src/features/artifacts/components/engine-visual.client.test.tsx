/*
 * Mounts the visuals of a chat on a fake engine in jsdom. The test plays the page inside the frame.
 * engine-visual.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  Window: dom.window.Window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { createRoot } = await import("react-dom/client");
const { UiActionsContext } = await import("@/shared/ui/agent/ui-block-view");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { EngineVisual } = await import("./EngineVisual");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

type Answer = (args: unknown[]) => unknown;
let engine: Record<string, Answer> = {};
let calls: Array<{ method: string; args: unknown[] }> = [];
const failed = (reason: string) => () => {
  throw Object.assign(new Error("raw engine text"), { reason });
};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const method = /\/visuals\/(\w+)$/.exec(String(input))?.[1];
  if (!method) return new Response("{}", { status: 404 });
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  calls.push({ method, args });
  try {
    return Response.json({ result: (await engine[method]!(args)) ?? null });
  } catch (error) {
    const { reason } = error as { reason: string };
    return Response.json(
      { code: "refused", message: "raw engine text", reason, detail: { code: "refused", message: "raw engine text", reason } },
      { status: 409 },
    );
  }
}) as typeof fetch;

const settle = (ms = 40) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const button = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button")].find(
    (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() === name,
  );
async function click(name: string) {
  const el = button(name);
  assert.ok(el, `${name} shows`);
  React.act(() => el.click());
  await settle();
}

let unmount = () => {};
let sent: unknown[] = [];
let pushed: string[] = [];
let selection: { onCite?: (text: string) => void; onAskSide?: (text: string) => void } = {};
async function mount() {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <AppRouterContext.Provider value={{ push: (to: string) => void pushed.push(to) } as never}>
        <UiActionsContext.Provider value={{ send: (message) => sent.push(message), busy: false }}>
          <EngineVisual chatId="chat-1" itemId="item-1" {...selection} />
        </UiActionsContext.Provider>
      </AppRouterContext.Provider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
}
afterEach(() => {
  unmount();
  unmount = () => {};
  engine = {};
  calls = [];
  sent = [];
  pushed = [];
  selection = {};
  setKeyRules(null);
  Reflect.deleteProperty(dom.window.navigator, "userActivation");
});

const PAGE = {
  kind: "html",
  title: "Sales",
  html: '<style id="t3-theme">:root{}</style><p>chart</p>',
  height: 300,
  heights: [[700, 420]],
};
const APP = {
  kind: "app",
  server: "maps",
  tool: "show",
  html: "<p>app</p>",
  proof: "proof-1",
  arguments: { city: "Haifa" },
  result: { content: [{ type: "text", text: "ok" }, { type: "bad" }] },
};

const frame = () => document.querySelector("iframe")!;
function post(data: unknown, ports: unknown[] = [], source: unknown = frame().contentWindow) {
  const event = new dom.window.MessageEvent("message", { data });
  Object.defineProperty(event, "source", { value: source });
  Object.defineProperty(event, "ports", { value: ports });
  React.act(() => void dom.window.dispatchEvent(event));
}

/** The first script of an app's page: it opens the port and answers each probe. */
async function connect() {
  const { port1, port2 } = new MessageChannel();
  const got: Array<Record<string, any>> = [];
  port1.onmessage = ({ data }: MessageEvent<{ alive?: number; message?: Record<string, any> }>) => {
    if (data.alive !== undefined) port1.postMessage({ alive: data.alive });
    else got.push(data.message!);
  };
  post({ t3: "t3-mcp-app-document", proof: APP.proof }, [port2]);
  let id = 0;
  return {
    got,
    port: port1,
    close: () => port1.close(),
    async ask(method: string, params: unknown) {
      const own = ++id;
      post({ jsonrpc: "2.0", id: own, method, params });
      await settle();
      return got.find((message) => message.id === own);
    },
    async tell(method: string, params: unknown = {}) {
      post({ jsonrpc: "2.0", method, params });
      await settle();
    },
  };
}

void test("a page shows in the sandboxed frame, at the measured height, with Skynet's colors", async () => {
  engine.open = () => PAGE;
  await mount();
  assert.deepEqual(calls, [{ method: "open", args: ["chat-1", "item-1"] }]);
  // A page never gets the origin of the app, and opens no window by itself.
  assert.equal(frame().getAttribute("sandbox"), "allow-scripts allow-forms allow-downloads");
  assert.equal(frame().getAttribute("referrerpolicy"), "no-referrer");
  assert.match(frame().srcdoc, /color-scheme:light.*<p>chart<\/p>/s);
  const box = document.querySelector<HTMLElement>('[style*="height"]')!;
  assert.equal(box.style.height, "420px");
  for (const height of [500, 600, 700, 800, 900, 1000, 1100])
    post({ jsonrpc: "2.0", method: "ui/notifications/size-changed", params: { height } });
  assert.equal(box.style.height, "900px", "a page that always grows stops");
});

void test("a page opens a link only after a click in the frame", async () => {
  engine.open = () => PAGE;
  await mount();
  const opened: unknown[] = [];
  dom.window.open = ((url: string) => void opened.push(url)) as unknown as typeof dom.window.open;
  const link = { jsonrpc: "2.0", id: 1, method: "ui/open-link", params: { url: "https://a.test/" } };
  post(link);
  assert.deepEqual(opened, []);
  frame().focus();
  Object.defineProperty(dom.window.navigator, "userActivation", { configurable: true, value: { isActive: true } });
  post(link);
  post({ ...link, params: { url: "javascript:alert(1)" } });
  assert.deepEqual(opened, ["https://a.test/"]);
  Reflect.deleteProperty(dom.window.navigator, "userActivation");
});

/** The user is in the page's frame, and just clicked or pressed a key there. */
function act() {
  frame().focus();
  Object.defineProperty(dom.window.navigator, "userActivation", { configurable: true, value: { isActive: true } });
}
const t3 = (method: string, params: unknown) => post({ jsonrpc: "2.0", method: `t3/notifications/${method}`, params });

void test("a page's link to a chat opens the chat in the app", async () => {
  engine.open = () => PAGE;
  await mount();
  const opened: unknown[] = [];
  dom.window.open = ((url: string) => void opened.push(url)) as unknown as typeof dom.window.open;
  const link = (url: string) => post({ jsonrpc: "2.0", id: 1, method: "ui/open-link", params: { url } });
  link("https://example.test/chat?chat=c%201");
  assert.deepEqual(pushed, [], "not without the user");
  act();
  link("https://example.test/chat?chat=c%201&next=x");
  link("https://other.test/chat?chat=c1");
  link("https://example.test/settings");
  assert.deepEqual(pushed, ["/chat?chat=c%201"]);
  assert.deepEqual(opened, ["https://other.test/chat?chat=c1", "https://example.test/settings"]);
});

void test("selected text of a page goes to the message or to a side chat", async () => {
  const used: string[] = [];
  selection = { onCite: (text) => used.push(`cite ${text}`), onAskSide: (text) => used.push(`side ${text}`) };
  engine.open = () => PAGE;
  await mount();
  assert.match(frame().srcdoc, /t3\/notifications\/selection/);
  const cite = msg("shared.agent.cite_selection");
  const side = msg("side_chats.command");
  const select = (text: string, scrolled = false) =>
    t3("selection", { text, left: 10, right: 30, top: 60, bottom: 80, scrolled });
  select("Haifa 12");
  assert.equal(button(cite), undefined, "not while the user is somewhere else");
  act();
  select("Haifa 12");
  await click(cite);
  assert.equal(button(cite), undefined, "the buttons go after the use");
  select("Haifa 13");
  await click(side);
  assert.deepEqual(used, ["cite Haifa 12", "side Haifa 13"]);
  select("Haifa 14");
  select("", true);
  assert.equal(button(cite), undefined, "a scroll hides them");
  select("x".repeat(8001));
  assert.equal(button(cite), undefined, "a too long text gives no buttons");
});

void test("a page without a message box has no selection report and no buttons", async () => {
  engine.open = () => PAGE;
  await mount();
  assert.doesNotMatch(frame().srcdoc, /t3\/notifications\/selection/);
  act();
  t3("selection", { text: "a", left: 1, right: 2, top: 3, bottom: 4, scrolled: false });
  assert.equal(button(msg("shared.agent.cite_selection")), undefined);
});

void test("a click on an image of a page opens it large, and never one from the web", async () => {
  engine.open = () => PAGE;
  await mount();
  const src = "data:image/png;base64,aGk=";
  const open = (image: string) => t3("open-image", { src: image, name: "Map", images: [{ src: image, name: "Map" }], index: 0 });
  open(src);
  assert.equal(document.querySelector('[role="dialog"]'), null, "not without the user");
  act();
  open("https://tracker.test/a.png");
  assert.equal(document.querySelector('[role="dialog"]'), null);
  open(src);
  await settle();
  assert.ok(document.querySelector(`[role="dialog"] img[src="${src}"]`));
});

void test("a page gives the app only the keys that move around", async () => {
  engine.open = () => PAGE;
  await mount();
  const told: Array<{ params: { shortcuts: Array<{ key: string }> } }> = [];
  frame().contentWindow!.postMessage = ((message: never) => void told.push(message)) as never;
  React.act(() => void frame().dispatchEvent(new dom.window.Event("load")));
  assert.deepEqual(told.at(-1)!.params.shortcuts.map(({ key }) => key), ["k", "b", "[", "]"]);
  React.act(() => setKeyRules([{ command: "sidebar.toggle", key: "mod+j" }, { command: "chat.new", key: "mod+n" }]));
  assert.deepEqual(told.at(-1)!.params.shortcuts.map(({ key }) => key), ["j"]);
  const heard: string[] = [];
  const listen = (event: KeyboardEvent) => heard.push(event.key);
  dom.window.addEventListener("keydown", listen);
  const mac = told.at(-1)!.params.shortcuts[0] as { key: string; metaKey?: boolean };
  const press = (key: string) =>
    t3("keydown", { key, code: `Key${key.toUpperCase()}`, metaKey: mac.metaKey, ctrlKey: !mac.metaKey, shiftKey: false, altKey: false, repeat: false });
  press("j");
  assert.deepEqual(heard, [], "not without the user");
  act();
  press("n");
  press("j");
  assert.deepEqual(heard, ["j"]);
  dom.window.removeEventListener("keydown", listen);
});

void test("a visual that did not load says so in plain words, and loads again", async () => {
  engine.open = failed("too_large");
  await mount();
  assert.match(document.body.textContent!, /The visual did not load\./);
  assert.doesNotMatch(document.body.textContent!, /raw engine text/);
  engine.open = () => PAGE;
  await click("Try again");
  assert.ok(frame());
});

void test("an engine that is off shows no visual", async () => {
  engine.open = failed("off");
  await mount();
  assert.equal(document.body.textContent, "");
});

void test("an app gets its call after the handshake and never the app's origin", async () => {
  engine.open = () => APP;
  await mount();
  assert.equal(frame().getAttribute("sandbox"), "allow-scripts allow-forms");
  assert.equal(frame().getAttribute("allow"), "");
  const app = await connect();
  const start = await app.ask("ui/initialize", {});
  assert.equal(start?.result.protocolVersion, "2026-01-26");
  assert.deepEqual(start?.result.hostContext.availableDisplayModes, ["inline"]);
  await app.tell("ui/notifications/initialized");
  assert.deepEqual(app.got.find((m) => m.method === "ui/notifications/tool-input")?.params, { arguments: { city: "Haifa" } });
  assert.deepEqual(app.got.find((m) => m.method === "ui/notifications/tool-result")?.params, { content: [{ type: "text", text: "ok" }] });
  await app.tell("ui/notifications/size-changed", { height: 9000 });
  assert.equal(document.querySelector<HTMLElement>('[style*="height"]')!.style.height, "2000px");
  app.close();
});

void test("an app gets the camera or an address on this computer only while the user allows it", async () => {
  const asks = { ...APP, clipboardWrite: true, deviceRights: ["camera", "geolocation"], localAddresses: ["http://localhost:8000"] };
  let page = 0;
  engine.open = () => ({ ...asks, proof: `proof-${++page}` });
  await mount();
  const flip = async (label: string) => {
    const name = [...document.querySelectorAll("section span[id]")].find((el) => el.textContent!.startsWith(label))!;
    const control = document.querySelector<HTMLElement>(`[role="switch"][aria-labelledby="${name.id}"]`)!;
    React.act(() => control.click());
    await settle();
  };
  const on = () => [...document.querySelectorAll('[role="switch"]')].map((el) => el.getAttribute("aria-checked"));
  assert.deepEqual(on(), ["false", "false", "false"]);
  assert.match(document.body.textContent!, /The maps app asks to use these\./);
  assert.match(document.body.textContent!, /http:\/\/localhost:8000/);
  assert.equal(frame().getAttribute("allow"), "clipboard-write");

  await flip("Camera");
  assert.equal(frame().getAttribute("allow"), "camera; clipboard-write");
  assert.deepEqual(on(), ["true", "false", "false"]);
  await flip("Addresses on this computer");
  assert.equal(frame().getAttribute("allow"), "camera; clipboard-write");
  await flip("Camera");
  assert.equal(frame().getAttribute("allow"), "clipboard-write");
  await flip("Addresses on this computer");
  assert.deepEqual(
    calls.map(({ args }) => args.slice(2)),
    [[], [], [true], [true], []],
  );
});

void test("a page may use any https host, as the engine lets it", async () => {
  engine.open = () => PAGE;
  await mount();
  assert.match(frame().srcdoc, /default-src 'unsafe-inline' 'unsafe-eval' https: wss: data: blob:;/);
});

void test("a tool that can change something runs only after the user allows it", async () => {
  engine.open = () => APP;
  engine.toolInfo = ([, , tool]) => ({ callable: tool !== "secret", readOnly: tool === "look", title: "Book it" });
  engine.callTool = () => ({ content: [{ type: "text", text: "done" }] });
  await mount();
  const app = await connect();
  const ran = () => calls.filter(({ method }) => method === "callTool").map(({ args }) => args[2]);

  assert.deepEqual((await app.ask("tools/call", { name: "look" }))?.result.content, [{ type: "text", text: "done" }]);
  assert.ok((await app.ask("tools/call", { name: "secret" }))?.error);
  assert.deepEqual(ran(), ["look"]);

  assert.equal(await app.ask("tools/call", { name: "book", arguments: { seat: 7 } }), undefined);
  assert.match(document.body.textContent!, /Allow maps to run Book it\?/);
  assert.match(document.body.textContent!, /book\n\{\n {2}"seat": 7/);
  await click("Cancel");
  assert.match(app.got.at(-1)?.error.message, /Declined/);
  assert.deepEqual(ran(), ["look"]);

  await app.ask("tools/call", { name: "book", arguments: { seat: 7 } });
  await click("Allow");
  assert.deepEqual(app.got.at(-1)?.result.content, [{ type: "text", text: "done" }]);
  assert.deepEqual(ran(), ["look", "book"]);
  app.close();
});

void test("a message of an app needs the user's OK and is not the user's own text", async () => {
  engine.open = () => APP;
  await mount();
  const app = await connect();
  await app.ask("ui/message", { role: "user", content: [{ type: "text", text: "Go on" }] });
  assert.deepEqual(sent, []);
  await click("Send");
  assert.deepEqual(sent, [{ text: "Go on", modelParts: [[0, 5]] }]);
  app.close();
});

void test("a failed engine call gives the app no engine text", async () => {
  engine.open = () => APP;
  engine.readResource = failed("session-stopped");
  await mount();
  const app = await connect();
  const answer = await app.ask("resources/read", { uri: "ui://x" });
  assert.equal(answer?.error.message, "Request failed.");
  app.close();
});

void test("an app that asks to close goes away, and comes back with a new page", async () => {
  engine.open = () => APP;
  await mount();
  const app = await connect();
  await app.tell("ui/notifications/request-teardown");
  assert.equal(document.querySelector("iframe"), null);
  assert.match(document.body.textContent!, /The maps app closed\./);
  await click("Show app");
  assert.ok(frame());
  assert.equal(calls.filter(({ method }) => method === "open").length, 2);
  app.close();
});

void test("an app that leaves its page stops, and another page gets no answer", async () => {
  engine.open = () => APP;
  await mount();
  const app = await connect();
  app.port.postMessage({ closed: true });
  await settle();
  assert.equal(document.querySelector("iframe"), null);
  assert.match(document.body.textContent!, /left its page/);
  app.close();
});

void test("a page without the right proof is stopped, and another window is ignored", async () => {
  engine.open = () => APP;
  await mount();
  post({ t3: "t3-mcp-app-document", proof: "wrong" }, [], dom.window);
  assert.ok(frame());
  post({ t3: "t3-mcp-app-document", proof: "wrong" });
  await settle();
  assert.match(document.body.textContent!, /The maps app did not load\./);
});

void test("an app fills the screen only after the user acts in it, and leaves it before a question", async () => {
  const proto = dom.window.HTMLElement.prototype as unknown as Record<string, unknown>;
  proto.showPopover = () => {};
  engine.open = () => APP;
  engine.toolInfo = () => ({ callable: true, readOnly: false });
  await mount();
  const app = await connect();
  const full = () => document.querySelector("[data-app-fullscreen]");
  const ask = () => app.ask("ui/request-display-mode", { mode: "fullscreen" });

  assert.equal((await ask())?.result.mode, "inline");
  assert.equal(full(), null);
  frame().focus();
  Object.defineProperty(dom.window.navigator, "userActivation", { configurable: true, value: { isActive: true } });
  dom.window.dispatchEvent(new dom.window.Event("keydown"));
  assert.equal((await ask())?.result.mode, "inline", "the user just worked in Skynet");
  const { now } = performance;
  performance.now = () => now.call(performance) + 6000;
  try {
    const page = frame();
    assert.equal((await ask())?.result.mode, "fullscreen");
    assert.ok(full());
    assert.equal(frame(), page, "the app keeps its page");
    await app.ask("tools/call", { name: "book" });
    assert.equal(full(), null);
    await click("Cancel");
    frame().focus();
    await ask();
    await click("Exit full screen");
    assert.equal(full(), null);
  } finally {
    performance.now = now;
    Reflect.deleteProperty(dom.window.navigator, "userActivation");
    delete proto.showPopover;
    app.close();
  }
});

void test("a file of an app is saved only after the user allows it", async () => {
  engine.open = () => APP;
  await mount();
  const saved: string[] = [];
  URL.createObjectURL = () => "blob:x";
  URL.revokeObjectURL = () => {};
  dom.window.HTMLAnchorElement.prototype.click = function () {
    saved.push(this.download);
  };
  const app = await connect();
  const file = { type: "resource", resource: { uri: "file:///trip.txt", mimeType: "text/plain", text: "hi" } };
  await app.ask("ui/download-file", { contents: [file] });
  assert.deepEqual(saved, []);
  await click("Save");
  assert.deepEqual(saved, ["trip.txt"]);
  app.close();
});

void test("a page and an app sit in the box that follows the preview width of Settings", async () => {
  for (const state of [PAGE, APP]) {
    engine.open = () => state;
    await mount();
    assert.ok(frame().closest('[class*="var(--preview-width,0px)"]'), "the frame is in the box");
    unmount();
    document.body.replaceChildren();
  }
});

void test("what an app tells the model goes to the engine, and a wrong form does not", async () => {
  engine.open = () => APP;
  engine.updateModelContext = () => null;
  await mount();
  const app = await connect();
  const content = [{ type: "text", text: "Seat 7 is free" }];
  const answer = await app.ask("ui/update-model-context", { content, structuredContent: { seat: 7 } });
  assert.deepEqual(answer?.result, {});
  assert.ok((await app.ask("ui/update-model-context", { content: "Seat 7" }))?.error);
  const told = calls.filter(({ method }) => method === "updateModelContext").map(({ args }) => args);
  assert.deepEqual(told.map((args) => args[2]), [{ content, structuredContent: { seat: 7 } }]);
  app.close();
});
