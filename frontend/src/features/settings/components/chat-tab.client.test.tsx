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

const env = { apiUrl: "https://api.example.test", localMode: false };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;

/** A test sets this to answer engine calls; undefined leaves the engine off. */
let engineAnswer: ((path: string, init?: RequestInit) => unknown) | null = null;
/** A test sets this to answer the calls about the offline model. */
let modelAnswer: ((language: string, method: string, path: string) => unknown) | null = null;
const server = { instructions: "Use short answers.", status: 200, puts: [] as string[] };
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname: path, searchParams } = new URL(String(input));
  if (modelAnswer && path.includes("/local/dictation")) {
    const body = init?.body ? (JSON.parse(String(init.body)) as { language: string }) : null;
    const language = body?.language ?? searchParams.get("language") ?? "";
    return Response.json(await modelAnswer(language, init?.method ?? "GET", path));
  }
  if (path.endsWith("/local/dictation")) {
    return Response.json({ available: true, languages: ["en", "he"], model: "unsupported" });
  }
  if (engineAnswer && path.includes("/local/engine/")) {
    const answer = engineAnswer(path.split("/local/engine/")[1]!, init);
    if (answer) return Response.json(answer);
  }
  // The app's own chat list follows the engine until the engine is off, and that would keep the process open.
  if (path.includes("/local/engine/v1/") || path.endsWith("/local/engine/watches")) {
    return Response.json({ code: "disconnected", reason: "off" }, { status: 503 });
  }
  if (path.endsWith("/local/engine/status")) return Response.json({ state: "off", message: null });
  if (!path.endsWith("/agent-instructions")) throw new Error(`unexpected request ${path}`);
  if (init?.method === "PUT") {
    const { instructions } = JSON.parse(String(init.body)) as { instructions: string };
    server.puts.push(instructions);
    if (server.status === 200) server.instructions = instructions.trim();
  }
  const body = server.status === 200 ? { instructions: server.instructions } : { detail: "failed" };
  return new Response(JSON.stringify(body), {
    status: server.status,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;

// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { DEFAULT_DEVICE_PREFS, parseDevicePrefs, readDevicePrefs, setDevicePrefs } = await import(
  "@/shared/lib/device-prefs"
);
const { HotkeysCard } = await import("@/features/agent-panel/components/HotkeysCard");
const { UserPrefsProvider } = await import("../hooks/use-user-prefs");
const { ChatTab } = await import("./ChatTab");

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
  env.localMode = false;
  engineAnswer = null;
  modelAnswer = null;
  delete (dom.window.navigator as unknown as { mediaDevices?: unknown }).mediaDevices;
  delete (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop;
  Object.assign(server, { instructions: "Use short answers.", status: 200, puts: [] });
});
after(() => dom.window.close());

async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider
        session={{ user: { email: "fixture@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <UserPrefsProvider>
          <TooltipProvider>{node}</TooltipProvider>
        </UserPrefsProvider>
      </SessionProvider>,
    ),
  );
  await React.act(() => new Promise<void>((r) => setTimeout(r, 0)));
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}

/** Type a whole new value into a field, as React sees it. */
const type = (field: HTMLInputElement | HTMLTextAreaElement, value: string) =>
  React.act(async () => {
    const proto = Object.getPrototypeOf(field) as object;
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

const labelled = <T extends Element>(root: Element, key: Parameters<typeof msg>[0]) =>
  root.querySelector<T>(`[aria-label="${msg(key)}"]`);

/** The switch of a row, found by the text that names it. */
const rowSwitch = (root: Element, key: Parameters<typeof msg>[0]) =>
  [...root.querySelectorAll<HTMLButtonElement>('button[role="switch"]')].find(
    (el) =>
      document.getElementById(el.getAttribute("aria-labelledby")!)?.textContent === msg(key),
  )!;

const saveButton = (root: Element) =>
  [...root.querySelectorAll("button")].find(
    (b) => b.textContent === msg("billing.payment_methods.save"),
  )!;

void test("the instructions load, save and stay as the server keeps them", async () => {
  const tab = await mount(<ChatTab />);
  const field = tab.querySelector("textarea")!;
  assert.equal(field.value, "Use short answers.");
  assert.equal(saveButton(tab).disabled, true, "nothing to save yet");
  await type(field, "Use metric units.  ");
  await React.act(async () => saveButton(tab).click());
  assert.deepEqual(server.puts, ["Use metric units.  "]);
  assert.equal(field.value, "Use metric units.");
  assert.equal(saveButton(tab).disabled, true);
});

void test("instructions that did not load cannot be saved over", async () => {
  server.status = 500;
  const tab = await mount(<ChatTab />);
  assert.equal(tab.querySelector("textarea")!.disabled, true);
  assert.equal(saveButton(tab).disabled, true);
  assert.equal(
    tab.querySelector('[role="alert"]')?.textContent,
    msg("settings.chat.instructions.load_error"),
  );
  assert.deepEqual(server.puts, []);
});

void test("a failed save keeps the user's text", async () => {
  const tab = await mount(<ChatTab />);
  const field = tab.querySelector("textarea")!;
  await type(field, "Use metric units.");
  server.status = 500;
  await React.act(async () => saveButton(tab).click());
  assert.equal(field.value, "Use metric units.");
  assert.equal(saveButton(tab).disabled, false);
});

void test("the switches save at once and follow a change from another window", async () => {
  const tab = await mount(<ChatTab />);
  const suggestions = rowSwitch(tab, "settings.chat.suggestions");
  assert.equal(suggestions.getAttribute("aria-checked"), "true");
  await React.act(async () => suggestions.click());
  assert.equal(readDevicePrefs().suggestions, false);
  assert.equal(suggestions.getAttribute("aria-checked"), "false");

  await React.act(async () => {
    localStorage.setItem("app.prefs.device", JSON.stringify({ showThinking: true }));
    dom.window.dispatchEvent(new dom.window.StorageEvent("storage", { key: "app.prefs.device" }));
  });
  assert.equal(suggestions.getAttribute("aria-checked"), "true");
  assert.equal(rowSwitch(tab, "settings.chat.thinking").getAttribute("aria-checked"), "true");
});

void test("the code mode switch is in the Chat tab, off by default, on the web and in the Mac app", async () => {
  for (const localMode of [false, true]) {
    env.localMode = localMode;
    const tab = await mount(<ChatTab />);
    const codeMode = rowSwitch(tab, "settings.agent.code_mode.label");
    assert.equal(codeMode?.getAttribute("aria-checked"), "false");
  }
});

void test("file links open in the panel and a double-click selects a word until the user changes them", async () => {
  const tab = await mount(<ChatTab />);
  const links = labelled(tab, "settings.chat.file_links")!;
  assert.match(links.textContent!, new RegExp(msg("settings.chat.file_links.panel")));
  await React.act(async () => setDevicePrefs({ fileLinkTarget: "dialog" }));
  assert.match(links.textContent!, new RegExp(msg("settings.chat.file_links.dialog")));

  const inline = rowSwitch(tab, "settings.chat.inline_code");
  assert.equal(inline.getAttribute("aria-checked"), "false");
  await React.act(async () => inline.click());
  assert.equal(readDevicePrefs().selectInlineCode, true);
});

void test("the browser rows show only in the Mac app, and a bad home page is not saved", async () => {
  const web = await mount(<ChatTab />);
  assert.equal(labelled(web, "settings.chat.browser_home"), null);
  assert.equal(labelled(web, "settings.chat.links"), null);

  env.localMode = true;
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = { browser: {} };
  const mac = await mount(<ChatTab />);
  assert.ok(labelled(mac, "settings.chat.links"));
  const section = labelled(mac, "settings.chat.links")!.closest("section")!;
  const rows = [...section.querySelectorAll("[aria-label]")].map((e) =>
    e.getAttribute("aria-label"),
  );
  assert.deepEqual(
    rows.slice(0, 2),
    [msg("settings.chat.file_links"), msg("settings.chat.links")],
    "the two link rows are neighbours",
  );
  const home = labelled<HTMLInputElement>(mac, "settings.chat.browser_home")!;
  const enter = () =>
    React.act(async () => {
      home.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
  await type(home, "file:///etc/hosts");
  await enter();
  assert.equal(home.getAttribute("aria-invalid"), "true");
  assert.equal(readDevicePrefs().browserHome, "");
  await type(home, "example.com");
  await enter();
  assert.equal(home.getAttribute("aria-invalid"), null);
  assert.equal(readDevicePrefs().browserHome, "https://example.com/");
});

void test("the shortcuts card shows the keys that Settings chose", async () => {
  const card = await mount(<HotkeysCard onClose={() => {}} />);
  const keys = (key: Parameters<typeof msg>[0]) => {
    const row = [...card.querySelectorAll("dt")].find((dt) => dt.textContent === msg(key));
    return row && [...row.nextElementSibling!.querySelectorAll("kbd")].map((k) => k.textContent);
  };
  assert.deepEqual(keys("agent.hotkeys.send"), ["Enter"]);
  assert.deepEqual(keys("agent.hotkeys.newline"), ["Shift", "Enter"]);
  assert.deepEqual(keys("agent.hotkeys.steer"), ["Ctrl", "Enter"]);
  await React.act(async () => setDevicePrefs({ sendKey: "mod-enter" }));
  assert.deepEqual(keys("agent.hotkeys.send"), ["Ctrl", "Enter"]);
  assert.deepEqual(keys("agent.hotkeys.newline"), ["Enter"]);
  assert.equal(keys("agent.hotkeys.steer"), undefined, "no key steers now");
});

void test("the dictation language shows only where dictation runs offline", async () => {
  const label = msg("settings.chat.dictation_language" as Parameters<typeof msg>[0]);
  const web = await mount(<ChatTab />);
  assert.ok(!web.textContent.includes(label));
  env.localMode = true;
  const mac = await mount(<ChatTab />);
  assert.ok(mac.textContent.includes(label));
});

// The texts of these rows reach the message catalog with the next generation run.
type Key = Parameters<typeof msg>[0];

void test("math, opening place, width and time format keep today's look until the user changes them", async () => {
  const tab = await mount(<ChatTab />);
  const math = rowSwitch(tab, "settings.chat.math" as Key);
  const place = rowSwitch(tab, "settings.chat.open_at_last" as Key);
  assert.equal(math.getAttribute("aria-checked"), "true");
  assert.equal(place.getAttribute("aria-checked"), "false");
  const width = labelled(tab, "settings.chat.width" as Key)!;
  const time = labelled(tab, "settings.chat.time_format" as Key)!;
  assert.ok(width.textContent!.includes(msg("settings.chat.width.comfortable" as Key)));
  assert.ok(time.textContent!.includes(msg("settings.chat.time_format.locale" as Key)));

  await React.act(async () => math.click());
  await React.act(async () => place.click());
  assert.equal(readDevicePrefs().renderMath, false);
  assert.equal(readDevicePrefs().openAtLastMessage, true);
  await React.act(async () => setDevicePrefs({ chatWidth: "full", timeFormat: "24-hour" }));
  assert.ok(width.textContent!.includes(msg("settings.chat.width.full" as Key)));
  assert.ok(time.textContent!.includes(msg("settings.chat.time_format.24" as Key)));
});

void test("compaction in the background shows only where CLI chats run", async () => {
  const key = "settings.chat.compact_background" as Key;
  assert.equal(rowSwitch(await mount(<ChatTab />), key), undefined);
  env.localMode = true;
  const compact = rowSwitch(await mount(<ChatTab />), key);
  assert.equal(compact.getAttribute("aria-checked"), "false");
  await React.act(async () => compact.click());
  assert.equal(readDevicePrefs().compactInBackground, true);
});

void test("the draft, skill list, panel and place switches are kept, and the last three show only where CLI chats run", async () => {
  const rows = [
    ["settings.formatted_draft.title", "formattedDraft", true],
    ["settings.slash_skills.title", "skillsInSlashMenu", true],
    ["settings.open_panels.title", "openPanels", false],
    ["settings.fold_updates.title", "foldBackgroundUpdates", false],
    ["settings.chat.keep_place", "keepChatPlace", false],
  ] as const;
  const web = await mount(<ChatTab />);
  assert.deepEqual(
    rows.map(([key]) => rowSwitch(web, key as Key) !== undefined),
    [true, false, false, false, false],
  );
  env.localMode = true;
  for (const [key, field, first] of rows) {
    const row = rowSwitch(await mount(<ChatTab />), key as Key);
    assert.equal(row.getAttribute("aria-checked"), String(first), key);
    await React.act(async () => row.click());
    assert.equal(parseDevicePrefs(localStorage.getItem("app.prefs.device"))[field], !first, key);
    const again = rowSwitch(await mount(<ChatTab />), key as Key);
    assert.equal(again.getAttribute("aria-checked"), String(!first), key);
  }
});

void test("skipping silence in dictation is on, and shows only where offline dictation runs", async () => {
  const key = "settings.chat.skip_silence" as Key;
  assert.equal(rowSwitch(await mount(<ChatTab />), key), undefined);
  env.localMode = true;
  const skip = rowSwitch(await mount(<ChatTab />), key);
  assert.equal(skip.getAttribute("aria-checked"), "true");
  await React.act(async () => skip.click());
  assert.equal(readDevicePrefs().skipSilence, false);
});

void test("where side chats open shows only where CLI chats run", async () => {
  const key = "settings.chat.side_chats" as Key;
  assert.equal(labelled(await mount(<ChatTab />), key), null);
  env.localMode = true;
  const target = labelled(await mount(<ChatTab />), key)!;
  assert.ok(target.textContent!.includes(msg("settings.chat.side_chats.panel" as Key)));
  await React.act(async () => setDevicePrefs({ sideChatTarget: "main" }));
  assert.ok(target.textContent!.includes(msg("settings.chat.side_chats.main" as Key)));
});

void test("the switch for pull request links shows only where local chats run, and saves", async () => {
  const key = "settings.chat.pull_links" as Key;
  assert.equal(rowSwitch(await mount(<ChatTab />), key), undefined);
  env.localMode = true;
  const links = rowSwitch(await mount(<ChatTab />), key);
  assert.equal(links.getAttribute("aria-checked"), "true");
  await React.act(async () => links.click());
  assert.equal(readDevicePrefs().pullLinksInApp, false);
});

void test("the browser rows show only with a desktop app that follows them", async () => {
  const key = "settings.browser.floating" as Key;
  env.localMode = true;
  const desktop = dom.window as unknown as { skynetDesktop: unknown };
  desktop.skynetDesktop = { browser: {} };
  assert.equal(rowSwitch(await mount(<ChatTab />), key), undefined);
  desktop.skynetDesktop = { browser: { setDefaults: async () => {} } };
  assert.ok(rowSwitch(await mount(<ChatTab />), key));
  env.localMode = false;
  assert.equal(rowSwitch(await mount(<ChatTab />), key), undefined);
});

void test("the browser rows save the agent's access, a profile and a search address", async () => {
  const { DEFAULT_BROWSER_PREFS, readBrowserPrefs, setBrowserPrefs } = await import(
    "@/shared/lib/browser-prefs"
  );
  const calls: Array<[string, unknown[]]> = [];
  const cleared: string[] = [];
  env.localMode = true;
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = {
    browser: { setDefaults: async () => {}, clearProfile: async (id: string) => cleared.push(id) },
  };
  let on = true;
  engineAnswer = (path, init) => {
    if (path === "status") return { state: "ready" };
    if (!path.startsWith("v1/browser/")) return undefined;
    const { args } = JSON.parse(String(init!.body)) as { args: unknown[] };
    const method = path.slice("v1/browser/".length);
    calls.push([method, args]);
    if (method === "setAgentAccess") on = (args[0] as { on: boolean }).on;
    return { result: method === "clearProfile" ? null : { on, folder: null } };
  };
  try {
    const tab = await mount(<ChatTab />);
    await React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
    const access = () => rowSwitch(tab, "settings.browser.access" as Key);
    assert.equal(access().getAttribute("aria-checked"), "true");
    await React.act(async () => access().click());
    await React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
    assert.deepEqual(calls.at(-1), ["setAgentAccess", [{ on: false }]]);
    assert.equal(access().getAttribute("aria-checked"), "false");

    const name = labelled<HTMLInputElement>(tab, "settings.browser.profiles.name" as Key)!;
    await type(name, " Work ");
    await React.act(async () =>
      labelled<HTMLButtonElement>(tab, "settings.browser.profiles.add" as Key)!.click(),
    );
    const [profile] = readBrowserPrefs().profiles;
    assert.equal(profile!.name, "Work");
    await React.act(async () =>
      tab
        .querySelector<HTMLButtonElement>(
          `[aria-label="${formatMsg("settings.browser.profiles.delete", { name: "Work" })}"]`,
        )!
        .click(),
    );
    assert.equal(cleared.length, 0, "the delete waits for the confirm");
    await React.act(async () =>
      [...document.querySelectorAll<HTMLButtonElement>('[role="alertdialog"] button, [role="dialog"] button')]
        .find((b) => b.textContent === msg("datasets.action.delete"))!
        .click(),
    );
    await React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
    assert.deepEqual(cleared, [profile!.id]);
    assert.deepEqual(calls.at(-1), ["clearProfile", [profile!.id]]);
    assert.deepEqual(readBrowserPrefs().profiles, []);

    // The engine that is off keeps nothing of a profile, so the delete still works.
    const running = engineAnswer;
    engineAnswer = (path, init) =>
      path === "status" ? { state: "off" } : path.endsWith("/clearProfile") ? undefined : running(path, init);
    await type(name, "Home");
    await React.act(async () =>
      labelled<HTMLButtonElement>(tab, "settings.browser.profiles.add" as Key)!.click(),
    );
    await React.act(async () =>
      tab
        .querySelector<HTMLButtonElement>(
          `[aria-label="${formatMsg("settings.browser.profiles.delete", { name: "Home" })}"]`,
        )!
        .click(),
    );
    await React.act(async () =>
      [...document.querySelectorAll<HTMLButtonElement>('[role="alertdialog"] button, [role="dialog"] button')]
        .find((b) => b.textContent === msg("datasets.action.delete"))!
        .click(),
    );
    await React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
    assert.equal(cleared.length, 2);
    assert.deepEqual(readBrowserPrefs().profiles, []);
    engineAnswer = running;

    await React.act(async () => void setBrowserPrefs({ searchEngine: "custom" }));
    const url = labelled<HTMLInputElement>(tab, "settings.browser.search_url" as Key)!;
    const enter = () =>
      React.act(async () => {
        url.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
    await type(url, "https://%s.example.com/");
    await enter();
    assert.equal(url.getAttribute("aria-invalid"), "true");
    assert.equal(readBrowserPrefs().customSearchUrl, "");
    await type(url, "https://example.com/?q=%s");
    await enter();
    assert.equal(readBrowserPrefs().customSearchUrl, "https://example.com/?q=%s");
  } finally {
    await React.act(async () => void setBrowserPrefs(DEFAULT_BROWSER_PREFS));
  }
});

const press = (root: Element, name: string) => {
  const button = [...root.querySelectorAll("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === name,
  );
  assert.ok(button, name);
  return React.act(async () => button.click());
};
const shows = (root: Element, name: string) =>
  [...root.querySelectorAll("button")].some(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === name,
  );
/** Give the page microphones. `ask` answers each request to record. */
function microphones(labels: string[], ask: () => Promise<unknown> = () => new Promise(() => {})) {
  Object.defineProperty(dom.window.navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: async () =>
        labels.map((label) => ({ kind: "audioinput", label, deviceId: `id-${label}` })),
      getUserMedia: ask,
    },
  });
}

void test("the microphones have an order, and the first connected one is in use", async () => {
  microphones(["Desk", "Phone"]);
  setDevicePrefs({ microphone: "Headset" });
  const tab = await mount(<ChatTab />);
  const rows = () =>
    [...labelled(tab, "settings.chat.microphones")!.querySelectorAll("li")].map((li) =>
      [...li.querySelectorAll("span")].map((span) => span.textContent).join("|"),
    );
  const system = msg("settings.chat.microphone.system");
  const used = msg("settings.chat.microphones.in_use");
  const gone = msg("settings.chat.microphones.unplugged");
  assert.deepEqual(rows(), [`1|Headset|${gone}`, `2|${system}|${used}`, "3|Desk|", "4|Phone|"]);
  await press(tab, formatMsg("settings.chat.microphones.up", { name: "Phone" }));
  await press(tab, formatMsg("settings.chat.microphones.up", { name: "Phone" }));
  assert.deepEqual(rows(), [`1|Headset|${gone}`, `2|Phone|${used}`, `3|${system}|`, "4|Desk|"]);
  assert.equal(readDevicePrefs().microphoneOrder, "Headset\nPhone\n\nDesk");
  await press(tab, formatMsg("settings.chat.microphones.forget", { name: "Headset" }));
  assert.deepEqual(rows(), [`1|Phone|${used}`, `2|${system}|`, "3|Desk|"]);
  assert.equal(shows(tab, formatMsg("settings.chat.microphones.forget", { name: "Phone" })), false);
});

void test("a microphone that was connected once stays in the order", async () => {
  microphones(["Desk"]);
  setDevicePrefs({ microphone: "", microphoneOrder: "" });
  await mount(<ChatTab />);
  assert.equal(readDevicePrefs().microphoneOrder, "\nDesk");
  assert.equal(readDevicePrefs().microphone, "", "the system's microphone stays the first choice");
});

void test("the microphone test records, plays back and lets the microphone go", async () => {
  const track = { stopped: 0, onended: null as (() => void) | null, stop: () => void track.stopped++ };
  const stream = { getTracks: () => [track] };
  let sound = true;
  let refuse: string | null = null;
  microphones(["Desk"], async () => {
    if (refuse) throw Object.assign(new Error("secret detail"), { name: refuse });
    return stream;
  });
  class Recorder {
    state = "inactive";
    mimeType = "audio/webm";
    ondataavailable: ((event: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      if (sound) this.ondataavailable?.({ data: new Blob(["voice"]) });
      this.onstop?.();
    }
  }
  Object.assign(globalThis, { MediaRecorder: Recorder });
  const played: string[] = [];
  dom.window.HTMLMediaElement.prototype.play = async function (this: HTMLMediaElement) {
    played.push(this.src);
  };
  const tab = await mount(<ChatTab />);
  const alert = () => tab.querySelector('p[role="alert"]')?.textContent;

  await press(tab, msg("settings.chat.mic_test.record"));
  await press(tab, msg("settings.chat.mic_test.stop"));
  assert.equal(track.stopped, 1);
  await press(tab, msg("settings.chat.mic_test.play"));
  assert.match(played[0]!, /^blob:/);
  await press(tab, msg("settings.chat.mic_test.discard"));
  assert.equal(shows(tab, msg("settings.chat.mic_test.play")), false);

  sound = false;
  await press(tab, msg("settings.chat.mic_test.record"));
  await press(tab, msg("settings.chat.mic_test.stop"));
  assert.equal(alert(), msg("settings.chat.mic_test.empty"));
  await press(tab, msg("settings.chat.mic_test.record"));
  await React.act(async () => track.onended!());
  assert.equal(alert(), msg("settings.chat.mic_test.disconnected"));

  for (const [name, text] of [
    ["NotAllowedError", "settings.chat.mic_test.refused"],
    ["NotFoundError", "settings.chat.mic_test.none"],
    ["AbortError", "settings.chat.mic_test.failed"],
  ] as const) {
    refuse = name;
    await press(tab, msg("settings.chat.mic_test.record"));
    assert.equal(alert(), msg(text));
  }
});

void test("a microphone that opens after the test was cancelled is let go", async () => {
  let open!: (stream: unknown) => void;
  let stopped = 0;
  microphones(["Desk"], () => new Promise((resolve) => (open = resolve)));
  Object.assign(globalThis, { MediaRecorder: class {} });
  const tab = await mount(<ChatTab />);
  await press(tab, msg("settings.chat.mic_test.record"));
  await press(tab, msg("settings.chat.mic_test.cancel"));
  await React.act(async () => open({ getTracks: () => [{ stop: () => stopped++ }] }));
  assert.equal(stopped, 1);
  assert.equal(shows(tab, msg("settings.chat.mic_test.stop")), false);
});

void test("the dictation model downloads, stops and leaves this computer", async () => {
  env.localMode = true;
  const models: Record<string, string> = { en: "missing", he: "ready" };
  const calls: string[] = [];
  let holdHebrew: Promise<void> | null = null;
  modelAnswer = async (language, method, path) => {
    if (method !== "GET") {
      calls.push(`${method} ${path.split("/local/")[1]} ${language}`);
      models[language] = method === "POST" && !path.endsWith("/cancel") ? "downloading" : "missing";
    } else if (language === "he") await holdHebrew;
    const model = models[language] ?? "unsupported";
    return { available: true, languages: ["en", "he"], model, done: 1024, total: 2048 };
  };
  const tab = await mount(<ChatTab />);
  await press(tab, msg("settings.chat.dictation_model.download"));
  assert.match(tab.textContent!, /Downloading the model for English: .*1 KB.* of .*2 KB/);
  await press(tab, msg("settings.chat.dictation_model.cancel"));
  assert.equal(shows(tab, msg("settings.chat.dictation_model.download")), true);

  await React.act(async () => setDevicePrefs({ dictationLanguage: "he" }));
  await press(tab, msg("settings.chat.dictation_model.remove"));
  assert.deepEqual(calls, [
    "POST dictation/model en",
    "POST dictation/model/cancel en",
    "DELETE dictation/model he",
  ]);

  // An answer about the language of before does not show under the language of now.
  models.he = "ready";
  await React.act(async () => setDevicePrefs({ dictationLanguage: "en" }));
  let release!: () => void;
  holdHebrew = new Promise((resolve) => (release = resolve));
  await React.act(async () => setDevicePrefs({ dictationLanguage: "he" }));
  await React.act(async () => setDevicePrefs({ dictationLanguage: "en" }));
  await React.act(async () => release());
  assert.equal(shows(tab, msg("settings.chat.dictation_model.remove")), false);
  assert.equal(shows(tab, msg("settings.chat.dictation_model.download")), true);
});

void test("raw audio is off until the user turns it on, and only the desktop app offers it", async () => {
  const env = dom.window as unknown as { __APP_ENV__?: object };
  const before = env.__APP_ENV__;
  const hosted = await mount(<ChatTab />);
  assert.equal(Boolean(rowSwitch(hosted, "settings.chat.raw_audio")), false);
  env.__APP_ENV__ = { ...before, localMode: true };
  try {
    const tab = await mount(<ChatTab />);
    const raw = rowSwitch(tab, "settings.chat.raw_audio");
    assert.equal(raw.getAttribute("aria-checked"), "false");
    await React.act(async () => raw.click());
    assert.equal(rowSwitch(tab, "settings.chat.raw_audio").getAttribute("aria-checked"), "true");
  } finally {
    env.__APP_ENV__ = before;
  }
});
