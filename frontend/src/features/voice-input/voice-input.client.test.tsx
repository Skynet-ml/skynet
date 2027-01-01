/* Who writes dictated words, on a mounted settings page. voice-input.render.test.ts spawns it through jiti. */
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
// jsdom has no layout, and an open menu scrolls to its choice.
dom.window.Element.prototype.scrollIntoView = () => {};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
});


interface Asked {
  method: string;
  args: unknown[];
}
let asked: Asked[] = [];
let on = true;
let answer: (method: string, args: unknown[]) => unknown = () => null;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const [, method] = new URL(String(input)).pathname.split("/v1/speech/");
  if (!method) return Response.json({ on, ready: on, state: on ? "ready" : "off" });
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  asked.push({ method, args });
  const result = await answer(method, args);
  return result instanceof Response ? result : Response.json({ result: result ?? null });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { msg } = await import("@/shared/lib/messages");
const { CleanUpSettings, DictationSourceSettings, DictationTest } = await import("./index");

const KEYS = { openai: false, xai: false, openrouter: false, elevenlabs: false };
const model = (id: string, more: object = {}) => ({
  id,
  name: `Model ${id}`,
  languages: ["en", "he"],
  recommended: true,
  live: false,
  translates: false,
  active: false,
  state: "downloadable",
  size: 2_000_000,
  downloaded: null,
  linkedFrom: null,
  failed: false,
  ...more,
});
const engine = (...models: object[]) => ({
  kind: "ready",
  acceleration: "auto",
  devices: [],
  keepLoaded: "min_5",
  models,
});
const settle = (ms = 60) => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)));
const page = () => document.body.textContent ?? "";
const button = (name: string) => {
  const found = [...document.querySelectorAll("button")].find(
    (one) => (one.getAttribute("aria-label") ?? one.textContent) === name,
  );
  assert.ok(found, `no button "${name}" in: ${page()}`);
  return found;
};
const click = async (name: string) => {
  await React.act(async () => button(name).click());
  await settle();
};
const type = (value: string) =>
  React.act(async () => {
    const input = document.querySelector("input")!;
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
const methods = () => asked.map(({ method }) => method);

let unmount: () => Promise<void> = async () => {};
async function show(view = <DictationSourceSettings />) {
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await React.act(async () => root.render(view));
  await settle();
  unmount = () => React.act(async () => root.unmount());
}

beforeEach(() => {
  asked = [];
  on = true;
  answer = () => KEYS;
});
afterEach(async () => {
  await unmount();
  setDevicePrefs({ dictationSource: "", dictationToEnglish: false });
  delete dom.window.skynetDesktop;
  document.body.replaceChildren();
});
after(() => dom.window.close());

void test("Skynet's own model is the choice until the user picks another", async () => {
  await show();
  assert.ok(page().includes(msg("speech.source.own_hint")));
  assert.deepEqual(new Set(methods()), new Set(["keys"]));
});

void test("a company's row says who gets the recording and that it can cost money", async () => {
  setDevicePrefs({ dictationSource: "elevenlabs" });
  await show();
  assert.match(page(), /go to ElevenLabs when you stop\. ElevenLabs can charge your account/);
});

void test("a key goes to the engine one time and does not come back to the page", async () => {
  setDevicePrefs({ dictationSource: "openai" });
  let saved = false;
  answer = (method) => {
    if (method === "saveKey") saved = true;
    if (method === "removeKey") saved = false;
    return { ...KEYS, openai: saved };
  };
  await show();
  assert.equal(document.querySelector("input")!.type, "password");
  await type(" made-up-key ");
  await click(msg("speech.key.save"));
  assert.deepEqual(asked.find(({ method }) => method === "saveKey")!.args, ["openai", "made-up-key"]);
  assert.equal(document.querySelector("input"), null);
  assert.ok(!document.body.innerHTML.includes("made-up-key"));
  await click(msg("speech.key.remove"));
  assert.ok(document.querySelector("input"));
});

void test("the sign-in of OpenRouter opens its page and takes its code", async () => {
  setDevicePrefs({ dictationSource: "openrouter" });
  const opened: unknown[] = [];
  dom.window.open = ((...args: unknown[]) => void opened.push(args)) as never;
  answer = (method) =>
    method === "startSignIn"
      ? { url: "https://sign-in.example.test/", state: "s1" }
      : method === "signInStatus"
        ? "pending"
        : KEYS;
  await show();
  await click(msg("speech.sign_in"));
  assert.deepEqual(opened, [["https://sign-in.example.test/", "_blank", "noopener,noreferrer"]]);
  await click(msg("speech.sign_in.use_code"));
  assert.deepEqual(
    asked.filter(({ method }) => method === "startSignIn").map(({ args }) => args),
    [[false], [true]],
  );
  await type("made-up-code");
  await click(msg("speech.key.save"));
  assert.deepEqual(asked.find(({ method }) => method === "finishSignIn")!.args, [
    { state: "s1", code: "made-up-code" },
  ]);
});

void test("a sign-in of OpenRouter goes on after one answer that does not come, and ends with the engine", async () => {
  setDevicePrefs({ dictationSource: "openrouter" });
  dom.window.open = (() => undefined) as never;
  const replies: unknown[] = [
    Response.json({ code: "disconnected", message: "x", reason: "starting" }, { status: 503 }),
    "pending",
    Response.json({ code: "disconnected", message: "x", reason: "off" }, { status: 503 }),
  ];
  answer = (method) => {
    if (method === "startSignIn") return { url: "https://sign-in.example.test/", state: "s1" };
    if (method === "signInStatus") return replies.shift();
    return method === "openRouterModels" ? [] : KEYS;
  };
  await show();
  await click(msg("speech.sign_in"));
  assert.ok(page().includes(msg("speech.sign_in.waiting")));
  await settle(2200);
  assert.equal(replies.length, 1, "the page asked again");
  assert.ok(page().includes(msg("speech.sign_in.waiting")));
  await settle(2200);
  assert.ok(!page().includes(msg("speech.sign_in.waiting")));
});

void test("the sign-in of OpenRouter ends by itself when the browser brings it back", async () => {
  setDevicePrefs({ dictationSource: "openrouter" });
  dom.window.open = (() => undefined) as never;
  let status = "signed-in";
  let saved = false;
  answer = (method) => {
    if (method === "startSignIn") return { url: "https://sign-in.example.test/", state: "s1" };
    if (method === "signInStatus") {
      saved = status === "signed-in";
      return status;
    }
    if (method === "openRouterModels") return [];
    return { ...KEYS, openrouter: saved };
  };
  await show();
  status = "pending";
  await click(msg("speech.sign_in"));
  assert.deepEqual(asked.find(({ method }) => method === "signInStatus")!.args, ["s1"]);
  assert.ok(page().includes(msg("speech.sign_in.waiting")));
  await click(msg("speech.cancel"));
  const count = methods().length;
  await settle(2200);
  assert.equal(methods().length, count, "a stopped sign-in asks no more");
  status = "signed-in";
  await click(msg("speech.sign_in"));
  assert.ok(page().includes(msg("speech.key.saved")));
  assert.ok(!methods().includes("finishSignIn"));
});

void test("a model downloads only after a click, and shows its size, source and progress", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  let state: object = {};
  answer = (method) => {
    if (method === "keys") return KEYS;
    if (method === "downloadModel") state = { state: "downloading", downloaded: 1_000_000 };
    if (method === "cancelDownload") state = {};
    return engine(model("a", state));
  };
  await show();
  assert.ok(!methods().includes("downloadModel"));
  assert.match(page(), /huggingface\.co/);
  assert.match(page(), /MB download/);
  await click(`${msg("speech.models.download")}: Model a`);
  assert.deepEqual(asked.find(({ method }) => method === "downloadModel")!.args, ["a"]);
  assert.ok(document.querySelector('[role="progressbar"]'));
  await click(`${msg("speech.models.cancel")}: Model a`);
  assert.equal(document.querySelector('[role="progressbar"]'), null);
});

void test("a folder of models comes only from the folder picker", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  answer = (method) => (method === "keys" ? KEYS : engine(model("a")));
  await show();
  assert.ok(!page().includes(msg("speech.models.link")), "a browser has no picker");
  await unmount();
  let picked = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
  const readers: unknown[] = [];
  dom.window.skynetDesktop = { pickFolder: async (_start: unknown, reader: unknown) => (readers.push(reader), picked) } as never;
  await show();
  await click(msg("speech.models.link"));
  assert.ok(!asked.some(({ method }) => method === "linkModels"), "the engine in Windows cannot read Linux");
  picked = "/picked";
  await click(msg("speech.models.link"));
  assert.deepEqual(asked.find(({ method }) => method === "linkModels")!.args, ["/picked"]);
  assert.deepEqual(readers, ["engine", "engine"]);
});

void test("English output is offered only when the model in use can translate", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  let translates = false;
  answer = (method) =>
    method === "keys" ? KEYS : engine(model("a", { active: true, state: "installed", translates }));
  await show();
  assert.ok(!page().includes(msg("speech.to_english")));
  await unmount();
  translates = true;
  await show();
  assert.ok(page().includes(msg("speech.to_english")));
});

void test("an engine without speech models says so, and one that fails offers another try", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  answer = (method) => (method === "keys" ? KEYS : { kind: "unsupported" });
  await show();
  assert.ok(page().includes(msg("agent.composer.speech_unsupported")));
  await unmount();
  answer = (method) =>
    method === "keys" ? KEYS : Response.json({ code: "failed", message: "no" }, { status: 500 });
  await show();
  await settle(200);
  assert.ok(button(msg("settings.retry")));
});

void test("with the engine off there is no choice, but a choice from before stays visible", async () => {
  on = false;
  await show();
  assert.equal(page(), "");
  await unmount();
  setDevicePrefs({ dictationSource: "xai" });
  await show();
  assert.ok(page().includes("xAI"));
});

void test("the dictation test shows the words of the chosen source, and no text model corrects them", async (t) => {
  let recorder: { ondataavailable?: (event: { data: Blob }) => void; onstop?: () => void; state: string };
  let stopped = 0;
  t.after(() => {
    delete (dom.window.navigator as { mediaDevices?: unknown }).mediaDevices;
    Reflect.deleteProperty(globalThis, "MediaRecorder");
    Reflect.deleteProperty(globalThis, "OfflineAudioContext");
  });
  Object.defineProperty(dom.window.navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: async () => [],
      getUserMedia: async () => ({ getTracks: () => [{ stop: () => (stopped += 1) }] }),
    },
  });
  Object.assign(globalThis, {
    MediaRecorder: class {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "";
      ondataavailable?: (event: { data: Blob }) => void;
      onstop?: () => void;
      constructor() {
        recorder = this;
      }
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.onstop?.();
      }
    },
  });
  Object.assign(globalThis, {
    OfflineAudioContext: class {
      decodeAudioData = async () => ({
        length: 2,
        numberOfChannels: 1,
        getChannelData: () => new Float32Array([0, 1]),
      });
    },
  });
  setDevicePrefs({ dictationSource: "openai", dictationCleanUp: true });
  t.after(() => setDevicePrefs({ dictationCleanUp: false }));
  answer = (method) => (method === "keys" ? { ...KEYS, openai: true } : { text: "raw words" });
  await show(<DictationTest />);
  assert.deepEqual(methods(), [], "nothing starts before the user does");
  assert.ok(page().includes("go to OpenAI when you stop"), page());

  await click(msg("speech.test.start"));
  recorder!.ondataavailable!({ data: new Blob(["voice"]) });
  await click(msg("speech.test.stop"));
  assert.ok(page().includes("raw words"), page());
  assert.deepEqual(methods(), ["keys", "transcribe"], "the words go to no text model");
  assert.ok(stopped > 0, "the microphone is free again");

  answer = () => KEYS;
  await click(msg("speech.test.start"));
  assert.ok(page().includes(msg("agent.composer.speech_key_missing")), page());
  assert.ok(!page().includes("raw words"));
});

/** Opens the menu of a settings row and chooses one of its names. */
async function choose(row: string, name: string) {
  const press = (el: Element, key: string) =>
    React.act(async () => void el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true })));
  const menu = document.querySelector(`[role=combobox][aria-label="${row}"]`);
  assert.ok(menu, `no menu "${row}" in: ${page()}`);
  await press(menu, "ArrowDown");
  await settle();
  const option = [...document.querySelectorAll("[role=option]")].find((el) => el.textContent === name);
  assert.ok(option, `no "${name}"`);
  await press(option, "Enter");
  await settle();
}

void test("an installed model can be used or removed, and a linked one leaves the list but keeps its file", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  answer = (method) =>
    method === "engine"
      ? engine(
          model("a", { state: "installed", active: true }),
          model("b", { state: "installed" }),
          model("c", { state: "installed", linkedFrom: "/models" }),
        )
      : KEYS;
  await show();
  await click(`${msg("speech.models.use")}: Model b`);
  await click(`${msg("speech.models.remove")}: Model b`);
  await click(`${msg("speech.models.unlink")}: Model c`);
  assert.deepEqual(
    asked.filter(({ method }) => method.endsWith("Model")),
    [
      { method: "useModel", args: ["b"] },
      { method: "removeModel", args: ["b"] },
      { method: "removeModel", args: ["c"] },
    ],
  );
});

void test("the processor and the time in memory go to the engine, and the page shows what it keeps", async () => {
  setDevicePrefs({ dictationSource: "engine" });
  const kept = { acceleration: "auto", keepLoaded: "min_5" };
  answer = (method, [next]) => {
    if (method === "setAcceleration") kept.acceleration = String(next);
    if (method === "setKeepLoaded") kept.keepLoaded = String(next);
    return method === "keys"
      ? KEYS
      : { ...engine(model("a", { state: "installed", active: true })), devices: [{ id: "0", name: "Big GPU" }], ...kept };
  };
  await show();
  await choose(msg("speech.acceleration"), "Big GPU");
  await choose(msg("speech.keep_loaded"), msg("speech.keep_loaded.never"));
  assert.deepEqual(
    asked.filter(({ method }) => method.startsWith("set")),
    [
      { method: "setAcceleration", args: ["gpu:0"] },
      { method: "setKeepLoaded", args: ["never"] },
    ],
  );
  const shown = (row: string) => document.querySelector(`[role=combobox][aria-label="${row}"]`)!.textContent;
  assert.ok(shown(msg("speech.acceleration"))!.includes("Big GPU"));
  assert.ok(shown(msg("speech.keep_loaded"))!.includes(msg("speech.keep_loaded.never")));
});

void test("the model that corrects the words goes back to the default one", async (t) => {
  setDevicePrefs({ dictationCleanUp: true });
  t.after(() => setDevicePrefs({ dictationCleanUp: false }));
  let chosen: object | null = { account: "codex", model: "gpt" };
  answer = (method, args) => {
    if (method === "setCleanUpModel") chosen = (args[0] as object | undefined) ?? null;
    return { model: chosen };
  };
  await show(<CleanUpSettings />);
  await click(msg("speech.clean_up.model_reset"));
  assert.deepEqual(asked.find(({ method }) => method === "setCleanUpModel")!.args, []);
  assert.ok(page().includes(msg("speech.clean_up.model_default")));
  assert.ok(!page().includes(msg("speech.clean_up.model_reset")));
});
