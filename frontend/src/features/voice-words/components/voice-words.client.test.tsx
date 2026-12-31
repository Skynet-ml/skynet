/*
 * Mounts the word list of dictation, with a fake backend and engine.
 * voice-words.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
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
type Word = { term: string; aliases: string[] };
const engine = { state: "ready", words: [] as Word[], failList: false, failSave: false, saves: 0, wait: null as Promise<void> | null };
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname === "/local/engine/status") return json({ state: engine.state });
  if (pathname === "/local/engine/v1/voiceWords/list") {
    const { words } = engine;
    await engine.wait;
    return engine.failList ? json({ code: "internal", message: "raw list error" }, 502) : json({ result: words });
  }
  if (pathname === "/local/engine/v1/voiceWords/save") {
    engine.saves += 1;
    if (engine.failSave) return json({ code: "internal", message: "raw save error" }, 502);
    [engine.words] = (JSON.parse(String(init?.body)) as { args: [Word[]] }).args;
    return json({ result: engine.words });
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
const { readVoiceWords, saveVoiceWords } = await import("../use-voice-words");
const { VoiceWordsSetting } = await import("./VoiceWordsSetting");
const { cleanDictation } = await import("@/shared/ui/agent/dictation-cleanup");
after(() => dom.window.close());


type Key = Parameters<typeof msg>[0];
const text = (key: string) => msg(key as Key);
const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 20));
  });
const page = () => document.body.textContent ?? "";
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((each) => (each.getAttribute("aria-label") ?? each.textContent) === name);
async function press(name: string) {
  const target = button(name);
  assert.ok(target, `no "${name}": ${page()}`);
  await act(() => target.click());
}
async function type(field: number, value: string) {
  const input = document.querySelectorAll<HTMLInputElement>('[role="dialog"] input')[field]!;
  await act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
let unmount = async () => {};
async function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <TooltipProvider>
        <VoiceWordsSetting />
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
  Object.assign(engine, { state: "ready", words: [], failList: false, failSave: false, saves: 0, wait: null });
});

void test("a word is added, changed and removed, and dictation follows each time", async () => {
  await mount();
  await press(text("voice_words.add"));
  await type(0, "Skynet");
  await type(1, "sky net, sky knit");
  await press(msg("connectors.local_mcp.add_button"));
  assert.deepEqual(engine.words, [{ term: "Skynet", aliases: ["sky net", "sky knit"] }]);
  assert.equal(cleanDictation("open sky knit now", "en", false), "open Skynet now");

  await press(`${text("voice_words.edit")}: Skynet`);
  await type(1, "sky nut");
  await press(msg("project_actions.save"));
  assert.deepEqual(engine.words, [{ term: "Skynet", aliases: ["sky nut"] }]);

  await press(`${text("voice_words.remove")}: Skynet`);
  assert.deepEqual(engine.words, []);
  assert.equal(cleanDictation("open sky nut now", "en", false), "open sky nut now");
});

void test("a spelling that is already there is refused before the engine is asked", async () => {
  engine.words = [{ term: "Skynet", aliases: [] }];
  await mount();
  await press(text("voice_words.add"));
  await type(0, "skynet");
  await press(msg("connectors.local_mcp.add_button"));
  assert.ok(page().includes(text("voice_words.problem.twice")), page());
  assert.equal(engine.saves, 0);
});

void test("a failed save keeps the form and the list, with no raw error", async () => {
  engine.words = [{ term: "Skynet", aliases: [] }];
  engine.failSave = true;
  await mount();
  await press(text("voice_words.add"));
  await type(0, "Supabase");
  await press(msg("connectors.local_mcp.add_button"));
  assert.ok(document.querySelector('[role="dialog"]'));
  assert.ok(page().includes(msg("settings.upkeep.save_failed")), page());
  assert.doesNotMatch(page(), /raw save error/);
  await press(msg("settings.keys.cancel"));
  await press(`${text("voice_words.remove")}: Skynet`);
  assert.ok(button(`${text("voice_words.remove")}: Skynet`), "the word is still there");
});

void test("a list that cannot be read has a retry, and there is no row while the engine is off", async () => {
  engine.failList = true;
  await mount();
  assert.ok(page().includes(msg("settings.engine.load_failed")), page());
  engine.failList = false;
  engine.words = [{ term: "Skynet", aliases: [] }];
  await press(msg("settings.retry"));
  assert.ok(page().includes("Skynet"));
  await unmount();
  engine.state = "off";
  assert.equal((await mount()).textContent, "");
});

void test("a list that was asked for before a save does not undo the save", async () => {
  let release = () => {};
  engine.wait = new Promise((done) => (release = done));
  const early = readVoiceWords();
  const saved = [{ term: "Skynet", aliases: ["sky net"] }];
  await saveVoiceWords(saved);
  release();
  assert.deepEqual(await early, saved);
  assert.equal(cleanDictation("open sky net now", "en", false), "open Skynet now");
});
