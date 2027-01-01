/* Who reads the replies, on a mounted settings page. engine-voices.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/", pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  MutationObserver: dom.window.MutationObserver,
  HTMLInputElement: dom.window.HTMLInputElement,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  // The provider-logo styles read these from the global scope when they load.
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
dom.window.matchMedia = globalThis.matchMedia;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
});

let asked: string[] = [];
let answer: (method: string, args: unknown[]) => unknown = () => null;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const [, method] = new URL(String(input)).pathname.split("/local/engine/v1/");
  if (!method) return Response.json({ on: true, ready: true, state: "ready" });
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  asked.push([method, ...args].join(" "));
  const result = await answer(method, args);
  return result instanceof Response ? result : Response.json({ result: result ?? null });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { msg } = await import("@/shared/lib/messages");
const { READ_ALOUD_DEFAULTS } = await import("../reader");
const { ReadAloudSettings } = await import("./ReadAloudSettings");

const KEYS = { openai: false, xai: false, openrouter: false, elevenlabs: false };
const missing = { state: "downloadable", size: 2_000_000, downloaded: null, linkedFrom: null, failed: false };
const voiceModel = (id: string, download: object | null) => ({
  id,
  name: `Model ${id}`,
  languages: ["en"],
  recommended: true,
  voices: [{ id: `${id}-voice`, name: `Voice ${id}` }],
  setsSpeed: true,
  download,
});
const catalog = (more: object = {}) => ({
  defaultModel: "a",
  choosesModel: true,
  failed: false,
  exactWords: false,
  wordTiming: missing,
  models: [voiceModel("a", missing)],
  ...more,
});
const settle = (ms = 60) => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)));
const page = () => document.body.textContent ?? "";
const click = async (name: string) => {
  const found = [...document.querySelectorAll("button")].find(
    (one) => (one.getAttribute("aria-label") ?? one.textContent) === name,
  );
  assert.ok(found, `no button "${name}" in: ${page()}`);
  await React.act(async () => found.click());
  await settle();
};

let unmount: () => Promise<void> = async () => {};
async function show(source: (typeof READ_ALOUD_DEFAULTS)["source"] | undefined) {
  const settings = { ...READ_ALOUD_DEFAULTS, enabled: true, ...(source === undefined ? {} : { source }) };
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await React.act(async () =>
    root.render(
      <ReadAloudSettings settings={settings} voices={[]} sampling={false} onChange={() => {}} onSample={() => {}} />,
    ),
  );
  await settle();
  unmount = () => React.act(async () => root.unmount());
}

beforeEach(() => {
  asked = [];
  answer = (method) => (method === "speech/keys" ? KEYS : catalog());
});
afterEach(async () => {
  await unmount();
  document.body.replaceChildren();
});
after(() => dom.window.close());

void test("the voices of the computer read until the user picks another reader", async () => {
  await show(undefined);
  assert.ok(page().includes(msg("read_aloud.source.system_hint")));
  assert.deepEqual(asked, []);
});

void test("a company's row names who gets the text and the cost, and loads no voices without a key", async () => {
  await show("elevenlabs");
  assert.match(page(), /goes to ElevenLabs\. ElevenLabs can charge your account/);
  assert.deepEqual([...new Set(asked)], ["speech/keys"]);
});

void test("a company with a key shows its voices", async () => {
  answer = (method) =>
    method === "speech/keys" ? { ...KEYS, xai: true } : catalog({ models: [voiceModel("x", null)], wordTiming: null });
  await show("xai");
  assert.ok(asked.includes("readAloud/voices xai"));
  assert.match(page(), /Voice x/);
});

void test("a voice model shows its size and source, and downloads only on a click", async () => {
  await show("engine");
  assert.match(page(), /huggingface\.co, github\.com/);
  assert.match(page(), /1\.9 MB download/);
  assert.ok(!asked.some((call) => call.includes("downloadModel")));
  await click("Download: Model a");
  assert.deepEqual(asked.filter((call) => call.includes("downloadModel")), ["readAloud/downloadModel a"]);
});

void test("the word timing model is off, tells its licence, and downloads only on a click", async () => {
  await show("engine");
  assert.match(page(), /non-commercial use only/);
  assert.ok(!asked.some((call) => call.includes("word-timing")));
  await click("Download: Word timing model");
  assert.ok(asked.includes("readAloud/downloadModel word-timing"));
});

void test("an engine that cannot run voice models says so and offers no download", async () => {
  answer = () => catalog({ failed: true });
  await show("engine");
  assert.ok(page().includes(msg("read_aloud.engine_unsupported")));
  assert.ok(!page().includes(msg("speech.models.download")));
});

void test("a list that did not load can load again", async () => {
  answer = () => Response.json({ code: "local.engine.failed", message: "no", reason: null }, { status: 502 });
  await show("engine");
  answer = () => catalog();
  await click(msg("settings.retry"));
  assert.match(page(), /Model a/);
});
