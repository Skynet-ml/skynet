/** The device choices: how they are read and stored, and the shared code that obeys them. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test, { beforeEach } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

import { DEVICE_PREFS_INIT_SCRIPT } from "./device-prefs-script.ts";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const jiti = createJiti(import.meta.url, { alias: { "@/": `${src}/` } });

const dom = new JSDOM("<!doctype html><p>chat</p>", { url: "http://127.0.0.1:4000/" });
const page = dom.window as unknown as Window & Record<string, unknown>;
for (const name of ["window", "document", "localStorage", "Event"]) {
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value: name === "window" ? page : page[name],
  });
}

const prefs = await jiti.import<typeof import("./device-prefs")>("./device-prefs");
const { notifyUser } = await jiti.import<typeof import("./os-notifications")>("./os-notifications");
const { chosenMicrophone, listMicrophones, microphoneOrder, saveMicrophoneOrder } =
  await jiti.import<typeof import("./microphones")>("./microphones");
const { openInApp, registerLinkOpener } =
  await jiti.import<typeof import("./in-app-links")>("./in-app-links");

const KEY = "app.prefs.device";
const { DEFAULT_DEVICE_PREFS, homePageUrl, parseDevicePrefs, readDevicePrefs, setDevicePrefs } = prefs;

beforeEach(() => {
  delete page.__APP_ENV__;
  document.cookie = "app_device_prefs=;path=/;max-age=0";
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});

test("a missing, broken or old saved value gives the defaults", () => {
  for (const raw of [null, "", "{", "null", "3", "[]", '{"gone":true}']) {
    assert.deepEqual(parseDevicePrefs(raw), DEFAULT_DEVICE_PREFS, String(raw));
  }
});

test("one invalid field gets its default and the others stay", () => {
  const bad: Record<string, unknown> = {
    sendKey: "space",
    followUp: 1,
    suggestions: "no",
    compactIdle: "no",
    microphone: "x".repeat(501),
    microphoneOrder: "x".repeat(501),
    rawAudio: "yes",
    dictationLanguage: "not a language",
    removeHesitation: 1,
    chatSize: 90,
    uiFont: 'x"; color: red',
    uiSize: 60,
    promptFont: "a}b",
    promptSize: 2,
    terminalFont: 5,
    terminalSize: 3,
    keepStepsOpen: "yes",
    showThinking: null,
    reduceMotion: "off",
    cursorStyle: "beam",
    cursorBlink: 0,
    scrollback: 7,
    copyOnSelect: "true",
    notifyChat: "sometimes",
    notifySound: "loud",
    browserHome: "javascript:alert(1)",
    linkTarget: "tab",
    pullLinksInApp: "yes",
    fileLinkTarget: "window",
    selectInlineCode: "yes",
    diffLayout: "three",
    diffHideSpace: "yes",
    diffFiles: "some",
    diffHues: "pink",
    sidebarIssues: 1,
    sidebarPullRequests: "no",
    announcements: "all",
    statusInWindowTitle: 1,
    contrast: 900,
    coverPrivate: "yes",
    localUsageData: "all",
    compactInBackground: 1,
    chatWidth: "toString",
    timeFormat: "36-hour",
    renderMath: "no",
    openAtLastMessage: null,
    sideChatTarget: "window",
    chatDetails: "<b>",
    removeHesitation: "yes",
    removeRepeats: 1,
    skipSilence: 1,
    dictationSource: "somewhere",
    dictationRouterModel: "x".repeat(161),
    dictationToEnglish: "yes",
    dictationCorrectionWord: "x".repeat(51),
    dictationCleanUp: 1,
    dictationCleanUpInstructions: "x".repeat(501),
    dictationKeyMode: "press",
    usageLimitsAs: "both",
    usageHiddenModels: "x".repeat(1001),
    effortDisplay: "stars",
    htmlPreviewWidth: "toString",
    panelMotion: 401,
    samePanelWidth: "no",
    fontSmoothing: 0,
    sidebarGroupOrder: "name",
    chatRowLayout: "<b>",
    formattedDraft: "yes",
    skillsInSlashMenu: 1,
    openPanels: "no",
    foldBackgroundUpdates: 1,
    keepChatPlace: 1,
    joinNotices: "no",
    joinNoticesMutedUntil: "later",
  };
  assert.deepEqual(Object.keys(bad).sort(), Object.keys(DEFAULT_DEVICE_PREFS).sort());
  assert.deepEqual(parseDevicePrefs(JSON.stringify(bad)), DEFAULT_DEVICE_PREFS);
  assert.deepEqual(parseDevicePrefs(JSON.stringify({ ...bad, chatSize: 16 })), {
    ...DEFAULT_DEVICE_PREFS,
    chatSize: 16,
  });
});

test("only choices that differ from the default are stored, and an invalid one changes nothing", () => {
  setDevicePrefs({ sendKey: "mod-enter", chatSize: 14 });
  assert.equal(localStorage.getItem(KEY), '{"sendKey":"mod-enter"}');
  setDevicePrefs({ chatSize: 200, browserHome: "file:///etc/hosts" });
  assert.equal(localStorage.getItem(KEY), '{"sendKey":"mod-enter"}');
  setDevicePrefs({ sendKey: "enter" });
  assert.equal(localStorage.getItem(KEY), "{}");
});

test("a website visit writes no cookie; the Mac app does", () => {
  setDevicePrefs({ showThinking: true });
  assert.equal(document.cookie, "");
  page.__APP_ENV__ = { apiUrl: "http://127.0.0.1:4000", localMode: true };
  setDevicePrefs({ showThinking: true });
  assert.match(decodeURIComponent(document.cookie), /^app_device_prefs=\{"showThinking":true\}$/);
});

test("the home page accepts web addresses only", () => {
  assert.equal(homePageUrl("  "), "");
  assert.equal(homePageUrl("example.com"), "https://example.com/");
  assert.equal(homePageUrl("localhost:5173/app"), "http://localhost:5173/app");
  assert.equal(homePageUrl("http://example.com/a?b=1"), "http://example.com/a?b=1");
  for (const bad of [
    "file:///etc/hosts",
    "javascript:alert(1)",
    "https://user:pass@example.com",
    "two words",
    `https://example.com/${"a".repeat(500)}`,
  ]) {
    assert.equal(homePageUrl(bad), null, bad);
  }
});

test("the chat text size and reduced motion reach the page", () => {
  const root = document.documentElement;
  assert.equal(root.style.getPropertyValue("--chat-font-size"), "");
  assert.equal(root.hasAttribute("data-reduce-motion"), false);
  setDevicePrefs({ chatSize: 18, reduceMotion: "on" });
  assert.equal(root.style.getPropertyValue("--chat-font-size"), "1.125rem");
  assert.equal(root.hasAttribute("data-reduce-motion"), true);
  setDevicePrefs({ chatSize: 14, reduceMotion: "system" });
  assert.equal(root.style.getPropertyValue("--chat-font-size"), "");
  assert.equal(root.hasAttribute("data-reduce-motion"), false);
});

/** Load a page that ran the init script with a saved value and a system motion choice. */
function firstPaint(saved: string | null, cookie?: string, systemReduces = false) {
  const next = new JSDOM("<!doctype html>", {
    url: "http://127.0.0.1:4000/",
    runScripts: "outside-only",
  });
  const w = next.window;
  w.matchMedia = ((media: string) =>
    Object.assign(new w.EventTarget(), {
      media,
      matches: systemReduces,
    })) as unknown as typeof w.matchMedia;
  if (saved !== null) w.localStorage.setItem(KEY, saved);
  if (cookie) w.document.cookie = `app_device_prefs=${encodeURIComponent(cookie)};path=/`;
  w.eval(DEVICE_PREFS_INIT_SCRIPT);
  return w;
}

test("the first paint has the saved size and motion; a broken value changes nothing", () => {
  const size = (w: ReturnType<typeof firstPaint>) =>
    w.document.documentElement.style.getPropertyValue("--chat-font-size");
  const saved = firstPaint('{"chatSize":20,"reduceMotion":"on"}');
  assert.equal(size(saved), "1.25rem");
  assert.equal(saved.document.documentElement.hasAttribute("data-reduce-motion"), true);
  assert.equal(size(firstPaint('{"chatSize":20}', '{"chatSize":12}')), "0.75rem");
  for (const raw of [null, "{", "null", '{"chatSize":900}', '{"chatSize":"20px"}']) {
    const w = firstPaint(raw);
    assert.equal(size(w), "", String(raw));
    assert.equal(w.document.documentElement.hasAttribute("data-reduce-motion"), false);
  }
});

test("the user's fonts and sizes reach the page, also at the first paint, and leave no trace after", () => {
  const chosen = { uiFont: "Avenir Next", uiSize: 20, promptFont: "Menlo", promptSize: 18, chatSize: 15 };
  setDevicePrefs(chosen);
  const later = document.documentElement;
  const first = firstPaint(JSON.stringify(chosen)).document.documentElement;
  for (const root of [later, first]) {
    assert.equal(root.style.fontSize, "20px");
    assert.equal(root.style.getPropertyValue("--own-ui-font"), '"Avenir Next"');
    assert.equal(root.style.getPropertyValue("--own-prompt-font"), '"Menlo"');
    assert.equal(root.style.getPropertyValue("--own-prompt-size"), "18px");
    assert.equal(root.style.getPropertyValue("--chat-font-size"), "0.75rem", "the chat keeps its px size");
    for (const name of ["ui-font", "prompt-font", "prompt-size"])
      assert.equal(root.hasAttribute(`data-own-${name}`), true, name);
  }
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
  const plain = firstPaint('{"uiFont":"a;b","uiSize":900,"promptSize":"x"}').document.documentElement;
  for (const root of [later, plain]) {
    assert.equal(root.style.fontSize, "");
    assert.equal(root.style.getPropertyValue("--own-ui-font"), "");
    assert.equal(root.hasAttribute("data-own-ui-font"), false);
    assert.equal(root.hasAttribute("data-own-prompt-size"), false);
  }
});

test("motion queries follow the choice at once, and other queries stay as they are", () => {
  const w = firstPaint(null);
  const query = w.matchMedia("(prefers-reduced-motion: reduce)");
  const seen: boolean[] = [];
  const listen = (e: Event) => seen.push((e as MediaQueryListEvent).matches);
  query.addEventListener("change", listen);
  const choose = (on: boolean) => {
    w.document.documentElement.toggleAttribute("data-reduce-motion", on);
    w.dispatchEvent(new w.Event("skynet:reduce-motion"));
  };
  assert.equal(query.matches, false);
  choose(true);
  assert.equal(query.matches, true);
  assert.equal(w.matchMedia("(min-width: 1px)").matches, false);
  choose(false);
  query.removeEventListener("change", listen);
  choose(true);
  assert.deepEqual(seen, [true, false]);
  assert.equal(firstPaint(null, undefined, true).matchMedia("(prefers-reduced-motion)").matches, true);
});

test("a finished reply alerts by the chosen rule, with or without a sound", () => {
  const sent: Array<{ title: string; silent?: boolean | null }> = [];
  class FakeNotification {
    static permission = "granted";
    constructor(title: string, options: NotificationOptions) {
      sent.push({ title, silent: options.silent });
    }
  }
  page.Notification = FakeNotification;
  Object.defineProperty(globalThis, "Notification", {
    configurable: true,
    value: FakeNotification,
  });
  let focused = true;
  document.hasFocus = () => focused;
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  const count = (choice: Parameters<typeof setDevicePrefs>[0]) => {
    setDevicePrefs(choice);
    sent.length = 0;
    focused = true;
    notifyUser("Done");
    const here = sent.length;
    focused = false;
    notifyUser("Done");
    return [here, sent.length - here];
  };
  assert.deepEqual(count({}), [0, 1], "default: only while away");
  assert.equal(sent[0]?.silent, false);
  assert.deepEqual(count({ notifyChat: "always" }), [1, 1]);
  assert.deepEqual(count({ notifyChat: "never" }), [0, 0]);
  assert.deepEqual(count({ notifyChat: "away", notifySound: false }), [0, 1]);
  assert.equal(sent[0]?.silent, true);
});

test("dictation asks for the chosen microphone and falls back when it is gone", async () => {
  let devices = [
    { kind: "audioinput", label: "Default - Desk mic", deviceId: "default" },
    { kind: "audioinput", label: "Desk mic", deviceId: "id-1" },
    { kind: "audioinput", label: "", deviceId: "id-2" },
    { kind: "videoinput", label: "Camera", deviceId: "id-3" },
  ];
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { mediaDevices: { enumerateDevices: async () => devices } },
  });
  assert.deepEqual((await listMicrophones()).map((d) => d.label), ["Desk mic"]);
  assert.equal(await chosenMicrophone(), true);
  setDevicePrefs({ microphone: "Desk mic" });
  assert.deepEqual(await chosenMicrophone(), { deviceId: { ideal: "id-1" } });
  devices = [];
  assert.equal(await chosenMicrophone(), true);
});

test("the first connected microphone of the saved order records", async () => {
  const mic = (label: string) => ({ kind: "audioinput", label, deviceId: `id-${label}` });
  let devices = [mic("Desk"), mic("Phone")];
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { mediaDevices: { enumerateDevices: async () => devices } },
  });
  // A new microphone goes directly below the system's, so it does not become the choice.
  assert.deepEqual(microphoneOrder(readDevicePrefs(), ["Desk", "Phone"]), ["", "Desk", "Phone"]);
  setDevicePrefs({ microphone: "Desk" });
  assert.deepEqual(microphoneOrder(readDevicePrefs(), ["Desk", "Phone"]), ["Desk", "", "Phone"]);
  saveMicrophoneOrder(["Headset", "Phone", "", "Desk"]);
  assert.deepEqual(await chosenMicrophone(), { deviceId: { ideal: "id-Phone" } });
  devices = [mic("Desk")];
  assert.equal(await chosenMicrophone(), true, "the system's is always connected");
  assert.deepEqual(microphoneOrder(readDevicePrefs(), ["New"]), ["Headset", "Phone", "", "New", "Desk"]);
  // Names that are too long together leave from the end, and the system's stays.
  saveMicrophoneOrder(["a".repeat(300), "b".repeat(300), ""]);
  assert.deepEqual(microphoneOrder(readDevicePrefs(), []), ["a".repeat(300), ""]);
});

test("a chat link opens in the app only when the user chose that and a browser pane is ready", () => {
  const opened: string[] = [];
  let onScreen = true;
  const click = (href: string | undefined, keys = {}) => {
    let stopped = false;
    openInApp(
      { defaultPrevented: false, preventDefault: () => (stopped = true), ...keys } as never,
      href,
    );
    return stopped;
  };
  const unregister = registerLinkOpener((url) => onScreen && opened.push(url) > 0);
  assert.equal(click("https://example.com/"), false, "default: the normal way");
  setDevicePrefs({ linkTarget: "app" });
  assert.equal(click("https://example.com/"), true);
  assert.equal(click("https://example.com/", { metaKey: true }), false);
  assert.equal(click("mailto:a@example.test"), false);
  assert.equal(click(undefined), false);
  onScreen = false;
  assert.equal(click("https://example.com/"), false);
  onScreen = true;
  unregister();
  assert.equal(click("https://example.com/"), false);
  assert.deepEqual(opened, ["https://example.com/"]);
});

test("reduced motion hides the light band of the effort slider", () => {
  const css = readFileSync(path.join(src, "app/globals.css"), "utf8");
  assert.match(css, /html\[data-reduce-motion\] \.effort-sweep \{\s*display: none;\s*\}/);
});

test("a run or inbox notice of the Mac app obeys the sound choice", async () => {
  const { showNative } = await jiti.import<
    typeof import("../../features/notifications/lib/native")
  >("../../features/notifications/lib/native");
  const silent: unknown[] = [];
  class FakeNotification {
    static permission = "granted";
    constructor(_title: string, options: NotificationOptions) {
      silent.push(options.silent);
    }
  }
  page.Notification = FakeNotification;
  Object.defineProperty(globalThis, "Notification", {
    configurable: true,
    value: FakeNotification,
  });
  const item = { id: 1, title: "Run finished", body: "", url: "/", tag: "run" };
  const show = () => showNative(item as unknown as Parameters<typeof showNative>[0], () => {});
  assert.equal(show(), true);
  setDevicePrefs({ notifySound: false });
  assert.equal(show(), true);
  assert.deepEqual(silent, [false, true]);
});

test("web push obeys the sound choice that the page stores for the service worker", async () => {
  const stores = new Map<string, Map<string, Response>>();
  const fakeCaches = {
    open: async (name: string) => {
      const store = stores.get(name) ?? new Map<string, Response>();
      stores.set(name, store);
      return { put: async (key: string, value: Response) => void store.set(key, value) };
    },
    delete: async (name: string) => stores.delete(name),
    match: async (key: string) => [...stores.values()].find((s) => s.has(key))?.get(key),
  };
  const handlers: Record<string, (event: unknown) => void> = {};
  const shown: NotificationOptions[] = [];
  const worker = {
    addEventListener: (type: string, handler: (event: unknown) => void) => {
      handlers[type] = handler;
    },
    registration: {
      showNotification: async (_title: string, options: NotificationOptions) => {
        shown.push(options);
      },
    },
  };
  const scope = { self: worker, caches: fakeCaches as { match: unknown } };
  vm.runInNewContext(readFileSync(path.join(src, "../public/sw.js"), "utf8"), scope);
  const push = async () => {
    let work: unknown;
    const data = { json: () => ({ title: "Run finished", tag: "run" }) };
    handlers.push!({ data, waitUntil: (promise: unknown) => (work = promise) });
    await work;
    return shown.at(-1)!;
  };
  const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

  page.caches = fakeCaches;
  Object.defineProperty(globalThis, "caches", { configurable: true, value: fakeCaches });
  try {
    assert.ok(!(await push()).silent, "no stored choice: sound on");
    setDevicePrefs({ notifySound: false });
    await settle();
    const quiet = await push();
    assert.equal(quiet.silent, true);
    assert.equal(quiet.tag, "run");
    // Fast changes end on the last choice.
    setDevicePrefs({ notifySound: true });
    setDevicePrefs({ notifySound: false });
    setDevicePrefs({ notifySound: true });
    await settle();
    assert.ok(!(await push()).silent);
    setDevicePrefs({ notifySound: false });
    await settle();
    scope.caches = { match: async () => Promise.reject(new Error("blocked")) };
    const count = shown.length;
    assert.ok(!(await push()).silent, "a read error: sound on");
    assert.equal(shown.length, count + 1, "and the notice still shows");
  } finally {
    delete page.caches;
    Reflect.deleteProperty(globalThis, "caches");
  }
});

test("a tab with no subscriber takes a change of another tab, and its next save keeps it", () => {
  assert.equal(prefs.readDevicePrefs().notifySound, true);
  const other = { sendKey: "mod-enter", reduceMotion: "on", notifySound: false };
  localStorage.setItem(KEY, JSON.stringify(other));
  page.dispatchEvent(new dom.window.StorageEvent("storage", { key: KEY }));
  assert.deepEqual(prefs.readDevicePrefs(), { ...DEFAULT_DEVICE_PREFS, ...other });
  assert.ok(document.documentElement.hasAttribute("data-reduce-motion"));
  setDevicePrefs({ chatSize: 16 });
  assert.deepEqual(JSON.parse(localStorage.getItem(KEY)!), { ...other, chatSize: 16 });
});

test("the chat width reaches the page, and the default keeps today's column", () => {
  const root = document.documentElement;
  const width = () => root.style.getPropertyValue("--chat-width");
  assert.equal(width(), "");
  setDevicePrefs({ chatWidth: "wide" });
  assert.equal(width(), "72rem");
  root.removeAttribute("style");
  vm.runInNewContext(DEVICE_PREFS_INIT_SCRIPT, { document, localStorage, window: page });
  assert.equal(width(), "72rem", "the first paint has the width");
  setDevicePrefs({ chatWidth: "comfortable" });
  assert.equal(width(), "");
});

void test("the contrast shows on the page at once and before the first paint", () => {
  const root = page.document.documentElement;
  prefs.setDevicePrefs({ contrast: 150 });
  assert.ok(root.hasAttribute("data-contrast"));
  assert.equal(root.style.getPropertyValue("--contrast"), "150");

  root.removeAttribute("data-contrast");
  root.style.removeProperty("--contrast");
  vm.runInNewContext(DEVICE_PREFS_INIT_SCRIPT, {
    document: page.document,
    localStorage: page.localStorage,
    window: page,
  });
  assert.ok(root.hasAttribute("data-contrast"));
  assert.equal(root.style.getPropertyValue("--contrast"), "150");

  prefs.setDevicePrefs({ contrast: 100 });
  assert.ok(!root.hasAttribute("data-contrast"));
  assert.equal(prefs.parseDevicePrefs(JSON.stringify({ contrast: 900 })).contrast, 100);
});

void test("preview width, panel motion and text edges reach the page, also before the first paint", () => {
  const root = document.documentElement;
  const shown = () => [
    root.style.getPropertyValue("--preview-width"),
    root.style.getPropertyValue("--panel-motion"),
    root.hasAttribute("data-system-smoothing"),
  ];
  assert.deepEqual(shown(), ["", "", false]);
  setDevicePrefs({ htmlPreviewWidth: "full", panelMotion: 0, fontSmoothing: false });
  const own = ["9999rem", "0ms", true];
  assert.deepEqual(shown(), own);
  root.removeAttribute("style");
  root.removeAttribute("data-system-smoothing");
  vm.runInNewContext(DEVICE_PREFS_INIT_SCRIPT, { document, localStorage, window: page });
  assert.deepEqual(shown(), own);
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
  assert.deepEqual(shown(), ["", "", false]);
});
