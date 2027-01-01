/*
 * Mounts the row of the model that writes titles and commit texts, with a fake backend and engine.
 * text-generation-setting.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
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

/** The fake engine behind the backend's local-engine routes. */
const engine = {
  state: "ready",
  model: { account: "claudeAgent", model: "opus", options: { effort: "high" } } as object,
  failGet: false,
  failSet: false,
  sets: [] as unknown[],
};
const CLIS = [
  {
    account: "claudeAgent",
    installed: true,
    models: [
      { id: "opus", name: "Opus", options: [] },
      { id: "haiku", name: "Haiku", options: [] },
      { id: "chat-only", name: "Chat only", options: [] },
    ],
  },
];
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname === "/local/engine/status") return json({ state: engine.state });
  if (pathname === "/local/engine/v1/models/listClis") return json({ result: CLIS });
  if (pathname === "/local/engine/v1/providers/list")
    return json({ result: [{ account: "claudeAgent", installed: true, signIn: "signed_in" }] });
  if (pathname === "/local/engine/v1/textGeneration/get")
    return engine.failGet
      ? json({ code: "internal", message: "raw get error" }, 502)
      : json({ result: { model: engine.model, choices: [{ account: "claudeAgent", models: ["opus", "haiku"] }] } });
  if (pathname === "/local/engine/v1/textGeneration/set") {
    const [choice] = (JSON.parse(String(init?.body)) as { args: object[] }).args;
    engine.sets.push(choice);
    if (engine.failSet) return json({ code: "internal", message: "raw set error" }, 502);
    engine.model = choice!;
    return json({ result: null });
  }
  return json({});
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
const { ToastContainer } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { TextGenerationSetting } = await import("./TextGenerationSetting");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
const page = () => document.body.textContent ?? "";
const key = (target: Element, name: string) =>
  target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));
const START = { ...engine };
let unmount = async () => {};
async function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <TooltipProvider>
        <TextGenerationSetting />
        <ToastContainer />
      </TooltipProvider>,
    ),
  );
  unmount = async () => {
    await act(() => root.unmount());
    container.remove();
  };
  return container;
}
afterEach(async () => {
  await unmount();
  Object.assign(engine, START, { sets: [] });
});
const trigger = () =>
  document.querySelector<HTMLElement>(`button[aria-label="${msg("agent.model_menu.label")}"]`)!;
const items = () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
/** Open the model list of the row. */
async function openModels() {
  trigger().focus();
  await act(() => key(trigger(), "Enter"));
  if (items().length === 0) {
    const selector = document.querySelector<HTMLElement>('[role="menu"] button[aria-expanded="false"]');
    assert.ok(selector, document.body.innerHTML);
    await act(() => selector.click());
  }
}
async function choose(name: string) {
  const row = items().find((each) => each.textContent?.includes(name));
  assert.ok(row, page());
  await act(() => row.click());
}
async function pick(name: string) {
  await openModels();
  await choose(name);
}

void test("the row shows the engine's model, lists only the models it allows, and saves a pick", async () => {
  const container = await mount();
  assert.ok(container.textContent?.includes(msg("text_generation.label")));
  assert.match(trigger().textContent ?? "", /Opus/);
  await openModels();
  assert.equal(items().some((each) => each.textContent?.includes("Chat only")), false);
  await choose("Haiku");
  assert.deepEqual(engine.sets, [{ account: "claudeAgent", model: "haiku" }]);
  assert.match(trigger().textContent ?? "", /Haiku/);
});

void test("a save that fails puts the old model back and shows no raw error", async () => {
  engine.failSet = true;
  await mount();
  await pick("Haiku");
  assert.equal(engine.sets.length, 1);
  assert.match(trigger().textContent ?? "", /Opus/);
  assert.ok(page().includes(msg("settings.upkeep.save_failed")), page());
  assert.doesNotMatch(page(), /raw set error/);
});

void test("a choice that cannot be read shows a failure with a retry, and no raw error", async () => {
  engine.failGet = true;
  await mount();
  trigger().focus();
  await act(() => key(trigger(), "Enter"));
  assert.ok(page().includes(msg("cli_models.load_failed")), page());
  assert.doesNotMatch(page(), /raw get error/);
});

void test("there is no row while the engine is off", async () => {
  engine.state = "off";
  const container = await mount();
  assert.equal(container.textContent, "");
});
