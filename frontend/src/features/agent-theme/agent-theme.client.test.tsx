/*
 * Mounts the hook that applies an agent's theme, with a fake backend and engine.
 * agent-theme.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
 */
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
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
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
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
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
  localMode: true,
};

const VARS = { "--background": "#101010", "--foreground": "#fafafa" };
const look = (change: object) => ({
  setAt: "",
  colors: null,
  missing: false,
  appearance: "",
  appearanceSetAt: "",
  id: "",
  css: "",
  background: "",
  rowLayout: {},
  rowLayoutSetAt: "",
  ...change,
});
const colors = { label: "Night", light: null, dark: VARS };

// jsdom has no constructed sheets: this one keeps its rules in a style element of its own page.
class FakeSheet {
  private readonly style = new JSDOM("<style></style>").window.document.querySelector("style")!;
  replaceSync(css: string) {
    this.style.textContent = css;
    for (const rule of Array.from(this.cssRules) as CSSStyleRule[]) {
      // jsdom's declarations have no item(), which each browser has.
      rule.style.item = (at) => rule.style[at] ?? "";
    }
  }
  get cssRules() {
    return this.style.sheet!.cssRules;
  }
  deleteRule(at: number) {
    this.style.sheet!.deleteRule(at);
  }
}
Object.assign(globalThis, {
  CSSStyleSheet: FakeSheet,
  CSSRule: { KEYFRAMES_RULE: 7, NAMESPACE_RULE: 10 },
});
Object.assign(document, { adoptedStyleSheets: [] });
const styles = () =>
  (document.adoptedStyleSheets as unknown as FakeSheet[])
    .flatMap((sheet) => Array.from(sheet.cssRules, (rule) => rule.cssText))
    .join("\n");
const picture = () => document.documentElement.style.getPropertyValue("--theme-background-image");
URL.createObjectURL = () => "blob:https://example.test/1";
URL.revokeObjectURL = () => {};

/** What the fake engine says, and what the backend was asked to keep. */
const state = {
  looks: [] as object[],
  status: 200,
  puts: [] as Array<Record<string, unknown>>,
  removed: 0,
  pictures: [] as string[],
  mimeType: "image/png",
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname === "/local/engine/status") return json({ state: "ready" });
  if (pathname === "/local/engine/v1/agentTheme/watch") {
    const lines = state.looks.map((value) => `${JSON.stringify({ type: "value", value })}\n`);
    // The stream stays open, as the engine's does.
    return new Response(
      new ReadableStream({ start: (c) => lines.forEach((line) => c.enqueue(new TextEncoder().encode(line))) }),
    );
  }
  if (pathname === "/local/engine/v1/agentTheme/background") {
    state.pictures.push(String(init?.body));
    return json({ result: { mimeType: state.mimeType, base64: "AA==" } });
  }
  if (pathname === "/account/app-theme" && init?.method === "PUT") {
    if (state.status !== 200) return json({ detail: "raw refusal" }, state.status);
    state.puts.push(JSON.parse(String(init.body)) as Record<string, unknown>);
    return json({ custom_theme: state.puts.at(-1) });
  }
  if (pathname === "/account/app-theme" && init?.method === "DELETE") {
    state.removed += 1;
    return json({ custom_theme: null });
  }
  return json({});
}) as typeof fetch;
dom.window.matchMedia = ((media: string) =>
  Object.assign(new dom.window.EventTarget(), { media, matches: false })) as unknown as typeof dom.window.matchMedia;
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ToastContainer } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { LocaleProvider, ThemeProvider, useColorTheme } = await import("@/shared/providers");
const { useAgentTheme } = await import("./use-agent-theme");
const { chatRowLayoutOf } = await import("./lib/row-layout");
const { readDevicePrefs, setDevicePrefs } = await import("@/shared/lib/device-prefs");
after(() => dom.window.close());

function Probe() {
  useAgentTheme();
  const { theme, setTheme, customTheme, setCustomTheme } = useColorTheme();
  return (
    <>
    <button type="button" data-probe="" onClick={() => setTheme("light")}>
      {`${theme}|${customTheme?.label ?? "none"}|${customTheme?.only ?? "both"}`}
    </button>
    <button type="button" data-remove="" onClick={() => setCustomTheme(null)}>
      {"Remove"}
    </button>
    </>
  );
}

let unmount = async () => {};
/** Opens the app again, as after a restart. */
async function open(...looks: object[]): Promise<string> {
  await unmount();
  state.looks = looks;
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
    unmount = async () => {};
  };
  await React.act(async () => {
    root.render(
      <LocaleProvider initialLocale="en">
        <ThemeProvider>
          <Probe />
          <ToastContainer />
        </ThemeProvider>
      </LocaleProvider>,
    );
    await new Promise((done) => setTimeout(done, 80));
  });
  return container.querySelector("[data-probe]")!.textContent!;
}
afterEach(async () => {
  await unmount();
  localStorage.clear();
  Object.assign(state, { looks: [], status: 200, puts: [], removed: 0, pictures: [], mimeType: "image/png" });
});

void test("an agent's colors become the account's colors, once for each set", async () => {
  assert.match(await open(look({ setAt: "2026-01-01T00:00:00Z", colors })), /\|Night\|dark$/);
  assert.deepEqual(state.puts, [
    { label: "Night", only: "dark", contrast: "normal", light: null, dark: VARS },
  ]);
  await open(look({ setAt: "2026-01-01T00:00:00Z", colors }));
  assert.equal(state.puts.length, 1, "the same set does not come back after a restart");
  await open(look({ setAt: "2026-01-02T00:00:00Z", colors: { ...colors, light: VARS } }));
  assert.equal(state.puts[1]!.only, null);
});

void test("the app's own colors take the agent's colors away", async () => {
  const seen = await open(
    look({ setAt: "2026-01-01T00:00:00Z", colors }),
    look({ setAt: "2026-01-02T00:00:00Z" }),
  );
  assert.match(seen, /\|none\|/);
  assert.equal(state.removed, 1);
});

void test("a light or dark choice applies once and keeps the colors", async () => {
  const dark = look({ appearance: "dark", appearanceSetAt: "2026-01-01T00:00:00Z" });
  assert.match(await open(dark), /^dark\|none/);
  assert.equal(state.puts.length, 0);
  await React.act(async () => document.querySelector<HTMLButtonElement>("[data-probe]")!.click());
  assert.match(await open(dark), /^light\|/, "what the user chose after it stays");
});

void test("a theme without its file yet waits; a lost save tries again; unreadable colors say so", async () => {
  const set = look({ setAt: "2026-01-01T00:00:00Z", colors });
  await open(look({ setAt: "2026-01-01T00:00:00Z", missing: true }));
  state.status = 503;
  assert.match(await open(set), /\|none\|/);
  state.status = 200;
  assert.match(await open(set), /\|Night\|/);
  state.status = 422;
  await open(look({ setAt: "2026-01-03T00:00:00Z", colors }));
  assert.match(document.body.textContent!, new RegExp(msg("agent_theme.refused")));
  assert.doesNotMatch(document.body.textContent!, /raw refusal/);
});

const styled = {
  id: "night",
  setAt: "2026-01-01T00:00:00Z",
  colors,
  css: '[data-slot="sidebar"] { color: red; background: url(https://example.test/a) }',
};

void test("a theme's style sheet shows without remote files, and leaves with the theme's colors", async () => {
  await open(look(styled));
  assert.match(styles(), /^\.app-sidebar-rail \{\s*color: red;\s*\}$/);
  await open(look(styled));
  assert.match(styles(), /color: red/, "it comes back after a restart");
  await React.act(async () => document.querySelector<HTMLButtonElement>("[data-remove]")!.click());
  assert.equal(styles(), "");
});

void test("a theme's picture shows from the bytes of the engine, and leaves with the theme", async () => {
  await open(look({ ...styled, background: "7" }));
  assert.equal(picture(), 'url("blob:https://example.test/1")');
  assert.deepEqual(state.pictures.map((body) => JSON.parse(body)), [{ args: ["night"] }]);
  await React.act(async () => document.querySelector<HTMLButtonElement>("[data-remove]")!.click());
  assert.equal(picture(), "");
  await unmount();
  state.mimeType = "text/html";
  localStorage.clear();
  await open(look({ ...styled, background: "8" }));
  assert.equal(picture(), "", "only a picture");
});

void test("an agent's row layout applies once, and the user's later choice stays", async () => {
  const rows = look({ rowLayout: { top: ["title", "time"] }, rowLayoutSetAt: "2026-01-01T00:00:00Z" });
  await open(rows);
  assert.match(readDevicePrefs().chatRowLayout, /^time:beside/);
  setDevicePrefs({ chatRowLayout: "" });
  await open(rows);
  assert.equal(readDevicePrefs().chatRowLayout, "");
});

void test("T3's lines become Skynet's row, and the pin keeps its place", () => {
  assert.equal(
    chatRowLayoutOf({
      top: ["title", "time"],
      middle: ["branch:compact", "terminals", "projectName"],
      bottom: ["environment:wide", "issues", "pullRequest", "subagents"],
      hidden: ["projectIcon", "agents"],
    }),
    "time:beside,branch:below,terminals:below,project:below,place:below,issues:below,pull:below,subagents:below,agent:hidden,pin:beside",
  );
  assert.equal(chatRowLayoutOf({}), "", "the standard row");
});
