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

const server = { instructions: "Use short answers.", status: 200, puts: [] as string[] };
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (path.endsWith("/local/dictation")) {
    return Response.json({ available: true, languages: ["en", "he"], model: "unsupported" });
  }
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
const { msg } = await import("@/shared/lib/messages");
const { DEFAULT_DEVICE_PREFS, readDevicePrefs, setDevicePrefs } = await import(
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
