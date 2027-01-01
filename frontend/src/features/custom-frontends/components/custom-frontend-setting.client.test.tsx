/* Settings > Chat on a mounted page. chat-tab.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  HTMLInputElement: dom.window.HTMLInputElement,
  NodeFilter: dom.window.NodeFilter,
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
  localStorage: dom.window.localStorage,
  KeyboardEvent: dom.window.KeyboardEvent,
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

const env = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { CustomFrontendSetting } = await import("./CustomFrontendSetting");

const { InterfaceRelay } = await import("./InterfaceRelay");

type State = { source: string | null; unavailable: boolean; recent?: string[] };
const calls: string[] = [];
let listener: ((state: State) => void) | null = null;
const desktop = (state: State) => ({
  customInterface: {
    state: async () => state,
    use: async (source: string) => (calls.push(`use ${source}`), { source, unavailable: true }),
    retry: async () => (calls.push("retry"), { source: "http://localhost:5173", unavailable: false }),
    restore: async () => (calls.push("restore"), { source: null, unavailable: false }),
    onChanged: (run: (state: State) => void) => {
      listener = run;
      return () => (listener = null);
    },
  },
});
const setDesktop = (value: unknown) => Object.assign(dom.window, { skynetDesktop: value });

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  setDesktop(undefined);
  env.localMode = true;
  calls.length = 0;
});
after(() => dom.window.close());

const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
async function mount(shown = <CustomFrontendSetting />) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider>{shown}</TooltipProvider>));
  await settle();
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}
const button = (label: string) =>
  [...document.querySelectorAll("button")].find((one) => (one.getAttribute("aria-label") ?? one.textContent) === label)!;
const click = async (label: string) => {
  await React.act(async () => button(label).click());
  await settle();
};

void test("there is no row without the desktop app, and none in remote mode", async () => {
  assert.equal((await mount()).textContent, "");
  setDesktop(desktop({ source: null, unavailable: false }));
  env.localMode = false;
  assert.equal((await mount()).textContent, "");
});

void test("a source is used only after the user trusts it, and a failed one says so", async () => {
  setDesktop(desktop({ source: null, unavailable: false }));
  const view = await mount();
  const field = view.querySelector("input")!;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, "http://localhost:5173");
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await click(msg("custom_frontends.use"));
  assert.deepEqual(calls, []);
  await click(msg("custom_frontends.trust"));
  assert.deepEqual(calls, ["use http://localhost:5173"]);
  assert.match(view.textContent, new RegExp(msg("custom_frontends.unavailable").slice(0, 20)));
  await click(msg("custom_frontends.retry"));
  assert.match(view.textContent, new RegExp(msg("custom_frontends.active")));
  await click(msg("custom_frontends.restore"));
  assert.deepEqual(calls, ["use http://localhost:5173", "retry", "restore"]);
  assert.ok(view.querySelector("input"));
});

void test("the folder window gives a folder of this computer, not one of the Linux engine", async () => {
  setDesktop({
    ...desktop({ source: null, unavailable: false }),
    pickPath: async (kind: string, reader: string) => (calls.push(`${kind} for ${reader}`), "C:\\pages"),
  });
  const view = await mount();
  await click(msg("shared.path.choose_folder"));
  assert.deepEqual(calls, ["folder for computer"]);
  assert.equal(view.querySelector("input")!.value, "C:\\pages");
});

void test("the way back in the app menu shows in the row", async () => {
  setDesktop(desktop({ source: "/tmp/page", unavailable: false }));
  const view = await mount();
  assert.match(view.textContent, /\/tmp\/page/);
  await React.act(async () => listener!({ source: null, unavailable: false }));
  assert.ok(view.querySelector("input"));
});

void test("a source from before asks for trust again, and the text says what the page can do", async () => {
  setDesktop(desktop({ source: null, unavailable: false, recent: ["/tmp/one", "http://localhost:3"] }));
  const view = await mount();
  assert.equal(view.querySelectorAll("li").length, 2);
  await click(formatMsg("custom_frontends.use_source", { source: "/tmp/one" }));
  assert.deepEqual(calls, []);
  assert.ok(document.body.textContent!.includes(msg("custom_frontends.trust_text_access")));
  await click(msg("custom_frontends.trust"));
  assert.deepEqual(calls, ["use /tmp/one"]);
});

void test("the hidden app page answers the requests of the custom page", async () => {
  let ask: (ask: unknown) => void = () => {};
  let ended = false;
  const answers: Array<{ id: number; type: string; value: unknown }> = [];
  const requests: Array<{ url: string; body: string }> = [];
  setDesktop({
    customInterface: {
      ...desktop({ source: "/tmp/page", unavailable: false }).customInterface,
      relay: (run: (ask: unknown) => void) => ((ask = run), () => (ended = true)),
      answer: (one: (typeof answers)[number]) => answers.push(one),
    },
  });
  const before = globalThis.fetch;
  let aborted = false;
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    requests.push({ url, body: String(init.body) });
    if (url.endsWith("/refuse")) return Response.json({ code: "refused", message: "no" }, { status: 409 });
    if (!url.endsWith("/watch")) return Response.json({ result: ["a chat"] });
    init.signal!.addEventListener("abort", () => (aborted = true));
    return new Response(new ReadableStream({ start: (out) => out.enqueue(new TextEncoder().encode('{"type":"value","value":7}\n')) }));
  }) as typeof fetch;
  try {
    await mount(<InterfaceRelay />);
    ask({ id: 1, op: "call", args: ["threads", "list", "x"] });
    ask({ id: 2, op: "call", args: ["threads", "refuse"] });
    ask({ id: 3, op: "watch", args: ["threads", "watch", []] });
    ask({ id: 4, op: "act", args: [9, "write", "ls"] });
    await settle();
    assert.match(requests[0]!.url, /\/local\/engine\/v1\/threads\/list$/);
    assert.equal(requests[0]!.body, '{"args":["x"]}');
    const byId = new Map(answers.map((one) => [one.id, one]));
    assert.deepEqual(byId.get(1), { id: 1, type: "result", value: ["a chat"] });
    assert.deepEqual(byId.get(2), { id: 2, type: "error", value: { code: "refused", message: "no", reason: null } });
    assert.deepEqual(byId.get(3), { id: 3, type: "value", value: 7 });
    assert.equal((byId.get(4)!.value as { code: string }).code, "not_found");
    await roots.pop()!();
    assert.ok(ended && aborted);
  } finally {
    globalThis.fetch = before;
  }
});
