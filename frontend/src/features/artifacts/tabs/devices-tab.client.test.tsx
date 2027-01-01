/*
 * Mounts the Devices tab and the Devices section of Settings in jsdom. devices-tab.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";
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
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { localMode: true, apiUrl: "" };

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { SettingsModalProvider, useSettingsModal } = await import("@/features/settings");
const { DevicesSection, FloatingDevice, useAgentDevices, useDevicePictures } = await import("@/features/devices");
const { watchEngineChats } = await import("@/features/local-engine");
const { readEngineState } = await import("@/features/local-runtime");
const { devicesTab } = await import("./devices-tab");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

const settle = (ms = 40) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const labelled = (label: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=switch]")].find(
    (el) => el.getAttribute("aria-label") === label || el.textContent === label,
  );
const press = async (label: string) => {
  const el = labelled(label);
  assert.ok(el, `no "${label}" in ${document.body.textContent}`);
  React.act(() => el.click());
  await settle();
};
const shows = (text: string) => assert.ok(document.body.textContent!.includes(text), `no "${text}" in ${document.body.textContent}`);

const PHONE = { id: "A-1", name: "iPhone 17", version: "iOS 26.2", platform: "ios", host: "local", physical: false, state: "off" };
const LOCAL = { id: "local", name: "This computer", kind: "local", status: "ready", platforms: ["ios"] };
const READY = {
  setUpDone: true,
  toolsUpdate: false,
  hosts: [LOCAL],
  enabled: true,
  status: "ready",
  devices: [PHONE],
  platforms: [{ platform: "ios", gap: null }, { platform: "android", gap: "android_sdk" }],
  agentsAllowed: false,
};
const OFF = { ...READY, enabled: false, status: "off", devices: [], platforms: [], hosts: [], setUpDone: false };
const DETAIL = { settings: { appearance: "light", textSize: "default", reduceMotion: false }, foregroundApp: { appId: "com.example.app" } };

/** A stand-in for the engine: it keeps the streams open and records each call. */
class Engine {
  state = "ready";
  devices: object = READY;
  calls: Array<[string, ...unknown[]]> = [];
  refused = new Map<string, object>();
  answers: Record<string, unknown> = {};
  streams = new Map<string, ReadableStreamDefaultController<Uint8Array>>();

  push(name: string, line: object) {
    this.streams.get(name)?.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`));
  }
  watchDevices(devices: object) {
    this.devices = devices;
    this.push("devices/watch", { type: "value", value: devices });
  }
  screen(value: object) {
    this.push("devices/openScreen", { type: "value", value });
  }
  called(name: string) {
    return this.calls.filter(([own]) => own === name).map(([, ...args]) => args);
  }
  fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/local/engine/status")) return Response.json({ state: this.state, message: null });
    const name = url.split("/local/engine/")[1]?.replace(/^v1\//, "");
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    this.calls.push([name, ...args]);
    const refusal = this.refused.get(name);
    if (refusal) return Response.json(refusal, { status: 409 });
    if (!name.endsWith("/watch") && !["devices/openScreen", "deviceTools/openEvents"].includes(name))
      return Response.json({ result: this.answers[name] ?? null });
    const stream = new ReadableStream<Uint8Array>({
      start: (controller) => void this.streams.set(name, controller),
    });
    if (name === "devices/watch") this.push(name, { type: "value", value: this.devices });
    else if (name === "threads/watch") this.push(name, { type: "value", value: [{ id: "chat-1" }] });
    else if (!name.endsWith("/watch")) this.push(name, { type: "session", id: "s1" });
    init?.signal?.addEventListener("abort", () => this.streams.delete(name));
    return new Response(stream);
  };
}

const pictures: File[] = [];
let unmount = () => {};
afterEach(() => unmount());

const addPictures = (files: File[]) => void pictures.push(...files);
function MessageBox() {
  useDevicePictures(addPictures);
  return null;
}
function SettingsPlace() {
  const { targetTab, targetFocus } = useSettingsModal();
  return <output>{`${targetTab}/${targetFocus}`}</output>;
}
let showPane: (shown: boolean) => void = () => {};
function Pane({ chatKey = null, start = null }: { chatKey?: string | null; start?: string | null }) {
  const [ref, setRef] = React.useState<string | null>(start);
  const [shown, setShown] = React.useState(true);
  showPane = setShown;
  const ctx = { chatKey, shown, setTabRef: (_: string, next: string | null) => setRef(next) };
  const tab = { id: "devices", kind: "devices", ref, pinned: false, preview: false };
  return <devicesTab.Body ctx={ctx as never} tab={tab as never} active />;
}

async function mount(engine: Engine, view: React.ReactNode = <Pane />) {
  pictures.length = 0;
  globalThis.fetch = engine.fetch as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <SettingsModalProvider>
          <MessageBox />
          <SettingsPlace />
          {view}
        </SettingsModalProvider>
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
  return host;
}

const FRAME = { type: "frame", key: true, timestamp: 1, data: btoa("x") };
let decoded: Array<{ type: string }> = [];
let broken: (() => void) | null = null;
Object.assign(globalThis, {
  EncodedVideoChunk: class {
    type: string;
    constructor(init: { type: string }) {
      this.type = init.type;
    }
  },
  VideoDecoder: class {
    state = "unconfigured";
    decodeQueueSize = 0;
    output: (frame: object) => void;
    constructor(init: { output: (frame: object) => void; error: () => void }) {
      this.output = init.output;
      broken = init.error;
    }
    configure() {
      this.state = "configured";
    }
    decode(chunk: { type: string }) {
      decoded.push(chunk);
      this.output({ displayWidth: 100, displayHeight: 200, close() {} });
    }
    close() {
      this.state = "closed";
    }
  },
});
const drawn: number[][] = [];
dom.window.HTMLCanvasElement.prototype.getContext = (() => ({
  setTransform() {},
  translate() {},
  rotate: (angle: number) => void drawn.push([angle]),
  drawImage() {},
})) as never;

/** Starts the phone from the list and opens its screen. */
async function openPhone(engine: Engine) {
  engine.answers["devices/start"] = { deviceId: "A-1" };
  await press(msg("devices.start_named", { name: "iPhone 17" }));
  await React.act(async () => engine.watchDevices({ ...READY, devices: [{ ...PHONE, state: "on" }] }));
  await settle();
}

void test("the tab turns device support on, starts a device and shows its live screen", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  decoded = [];
  const host = await mount(engine);
  assert.equal(engine.called("devices/setUp").length, 0);
  await press(msg("devices.support"));
  assert.equal(engine.called("devices/setUp").length, 1);
  await React.act(async () => engine.watchDevices({ ...READY, setUpDone: false }));
  await settle();
  await press(msg("devices.setup_next"));
  shows(msg("devices.gap_android_sdk"));
  await press(msg("devices.setup_next"));
  await press(msg("devices.agents"));
  assert.deepEqual(engine.called("devices/setAgentsAllowed"), [[true]]);
  await press(msg("devices.setup_done"));
  assert.equal(engine.called("deviceHosts/finishSetUp").length, 1);
  await React.act(async () => engine.watchDevices(READY));
  await settle();
  assert.equal(document.querySelector("[role=dialog]"), null);
  await openPhone(engine);
  assert.deepEqual(engine.called("devices/start"), [[{ deviceId: "A-1", platform: "ios" }]]);
  assert.deepEqual(engine.called("devices/openScreen"), [[{ deviceId: "A-1", platform: "ios" }]]);
  await React.act(async () => {
    engine.screen({ type: "config", codec: "avc1.640028", description: btoa("d") });
    // The first frame that can be shown is a key frame.
    engine.screen({ ...FRAME, key: false });
    engine.screen(FRAME);
  });
  await settle();
  assert.deepEqual(decoded.map(({ type }) => type), ["key"]);
  const canvas = host.querySelector("canvas")!;
  assert.deepEqual([canvas.width, canvas.height], [100, 200]);
  // The picture of an iPhone does not turn, so the canvas turns it.
  await React.act(async () => {
    engine.screen({ type: "screen", width: 100, height: 200, orientation: "landscape_left" });
    engine.screen(FRAME);
  });
  await settle();
  assert.deepEqual([canvas.width, canvas.height], [200, 100]);
  assert.deepEqual(drawn.at(-1), [Math.PI / 2]);
});

void test("the buttons and keys go to the device in their order", async () => {
  const engine = new Engine();
  const host = await mount(engine);
  await openPhone(engine);
  await press(msg("devices.button_home"));
  await press(msg("devices.rotate"));
  const screen = host.querySelector("canvas")!.closest("[tabindex]")!;
  React.act(() => void screen.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "a", bubbles: true })));
  await settle();
  assert.deepEqual(engine.called("sessions/s1/reply"), [
    [{ type: "button", button: "home" }],
    [{ type: "rotate" }],
    [{ type: "key", key: "a" }],
  ]);
});

void test("a picture of the screen goes to the message", async () => {
  const engine = new Engine();
  engine.answers["devices/picture"] = { mimeType: "image/png", base64: btoa("png") };
  await mount(engine);
  await openPhone(engine);
  await press(msg("devices.picture"));
  assert.deepEqual(pictures.map(({ name, type, size }) => [name, type, size]), [["iPhone 17.png", "image/png", 3]]);
});

void test("a screen that ends says so, and Connect again opens it again", async () => {
  const engine = new Engine();
  await mount(engine);
  await openPhone(engine);
  await React.act(async () => engine.screen({ type: "ended" }));
  await settle();
  shows(msg("devices.lost", { name: "iPhone 17" }));
  await press(msg("devices.reconnect"));
  assert.equal(engine.called("devices/openScreen").length, 2);
  assert.ok(labelled(msg("devices.button_home")));
});

void test("video that this browser cannot show ends as a lost connection, not as an empty screen", async () => {
  const engine = new Engine();
  await mount(engine);
  await openPhone(engine);
  await React.act(async () => engine.screen({ type: "config", codec: "avc1.640028" }));
  await settle();
  React.act(() => {
    for (let count = 0; count < 4; count++) broken!();
  });
  await settle();
  shows(msg("devices.lost", { name: "iPhone 17" }));
});

void test("an Android emulator that gets another id stays open", async () => {
  const engine = new Engine();
  const emulator = { id: "avd:Pixel", name: "Pixel 9", version: "Android 16", platform: "android", host: "local", physical: false, state: "off" };
  engine.devices = { ...READY, devices: [emulator] };
  engine.answers["devices/start"] = { deviceId: "emulator-5554" };
  await mount(engine);
  await press(msg("devices.start_named", { name: "Pixel 9" }));
  await React.act(async () => engine.watchDevices({ ...READY, devices: [{ ...emulator, id: "emulator-5554", state: "on" }] }));
  await settle();
  assert.deepEqual(engine.called("devices/openScreen"), [[{ deviceId: "emulator-5554", platform: "android" }]]);
});

void test("the tab shows a failed search and tries again, and an empty list leads to Settings", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  engine.refused.set("devices/setUp", { code: "refused", message: "npm failed" });
  await mount(engine);
  await press(msg("devices.support"));
  shows(msg("devices.failed"));
  assert.ok(!document.body.textContent!.includes("npm failed"));
  engine.refused.clear();
  await press(msg("devices.retry"));
  assert.equal(engine.called("devices/setUp").length, 2);
  await React.act(async () => engine.watchDevices({ ...READY, devices: [] }));
  await settle();
  await press(msg("devices.see_missing"));
  shows("code/devices");
});

void test("Settings lists the devices and changes what agents may do, without a set up by itself", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  await mount(engine, <DevicesSection />);
  shows(msg("devices.settings_empty"));
  assert.equal(engine.called("devices/setUp").length, 0);
  await press(msg("devices.refresh"));
  assert.equal(engine.called("devices/setUp").length, 1);
  await React.act(async () => engine.watchDevices(READY));
  await settle();
  shows(msg("devices.gap_android_sdk"));
  await press(msg("devices.agents"));
  assert.deepEqual(engine.called("devices/setAgentsAllowed"), [[true]]);
});

void test("the switch of the devices stays off after a refused set up, and a press tries again", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  engine.refused.set("devices/setUp", { code: "internal", message: "raw" });
  await mount(engine, <DevicesSection />);
  const checked = () => labelled(msg("devices.support"))?.getAttribute("aria-checked");
  await press(msg("devices.support"));
  shows(msg("devices.failed"));
  assert.equal(checked(), "false");
  engine.refused.clear();
  await press(msg("devices.support"));
  assert.equal(engine.called("devices/setUp").length, 2);
  assert.equal(engine.called("deviceHosts/turnOff").length, 0);
  await React.act(async () => engine.watchDevices(READY));
  await settle();
  assert.equal(checked(), "true");
});

void test("nothing shows while the engine is off", async () => {
  const engine = new Engine();
  engine.state = "off";
  // The page keeps the last state, which is the one of the test before.
  globalThis.fetch = engine.fetch as typeof fetch;
  await readEngineState();
  const host = await mount(engine, <><Pane /><DevicesSection /></>);
  assert.equal(host.textContent, "null/null");
  assert.deepEqual(engine.calls, []);
});

/** Opens a menu of Radix, which opens on the press and not on the click. */
const openMenu = async (label: string) => {
  const el = labelled(label);
  assert.ok(el, `no "${label}"`);
  React.act(() => void el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await settle();
};
const choose = async (text: string) => {
  const item = [...document.querySelectorAll<HTMLElement>("[role=menuitem]")].find((el) => el.textContent === text);
  assert.ok(item, `no item "${text}"`);
  React.act(() => item.click());
  await settle();
};
const write = async (label: string, value: string) => {
  const own = [...document.querySelectorAll("label")].find((el) => el.textContent === label);
  const input = (own && document.getElementById(own.htmlFor)) as HTMLInputElement | null;
  assert.ok(input, `no field "${label}"`);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle(5);
  return input;
};
const ON = { ...READY, devices: [{ ...PHONE, state: "on" }] };

void test("a host that reports a problem says so, with its own words behind a button", async () => {
  const engine = new Engine();
  const detail = "adb: device offline";
  const remote = { ...LOCAL, id: "mini", kind: "ssh", name: "Mac mini", detail: "ssh: slow answer" };
  engine.devices = { ...READY, hosts: [{ ...LOCAL, detail, incomplete: ["android"] }, remote] };
  engine.answers["deviceTools/detail"] = DETAIL;
  await mount(engine);
  shows(msg("devices.host_incomplete", { platforms: msg("devices.platform_android") }));
  shows(msg("devices.host_warning"));
  shows("Mac mini");
  const words = () => [...document.querySelectorAll("details")].map((own) => [own.open, own.querySelector("pre")!.textContent]);
  assert.deepEqual(words(), [[false, detail], [false, "ssh: slow answer"]]);
  await press(msg("devices.retry"));
  assert.deepEqual(engine.called("deviceHosts/retry"), [["local"]]);
  await press(msg("shared.dismiss"));
  assert.deepEqual(words(), [[false, "ssh: slow answer"]]);
  await press(msg("devices.start_named", { name: "iPhone 17" }));
  const on = { ...READY, hosts: [{ ...LOCAL, detail }], devices: [{ ...PHONE, state: "on" }] };
  await React.act(async () => engine.watchDevices(on));
  await settle();
  await press(msg("devices.tools"));
  assert.deepEqual(words(), [[false, detail]]);
  await React.act(async () => engine.watchDevices({ ...READY, status: "failed", devices: [], hosts: [{ ...LOCAL, status: "failed", detail: "npm failed" }] }));
  await settle();
  shows(msg("devices.failed"));
  assert.deepEqual(words(), [[false, "npm failed"]]);
});

void test("the power button of the open device closes it for its chat", async () => {
  const engine = new Engine();
  // The tab gives only a chat that the engine has.
  globalThis.fetch = engine.fetch as typeof fetch;
  const stopWatch = watchEngineChats(() => {});
  await settle();
  stopWatch();
  await mount(engine, <Pane chatKey="chat-1" />);
  await openPhone(engine);
  await press(msg("devices.turn_off"));
  assert.deepEqual(engine.called("devices/stop"), [[{ deviceId: "A-1", platform: "ios", chatId: "chat-1" }]]);
});

void test("the tools and the menu change the settings of the open device", async () => {
  const engine = new Engine();
  engine.answers["deviceTools/detail"] = DETAIL;
  engine.answers["deviceTools/act"] = { ...DETAIL, settings: { ...DETAIL.settings, appearance: "dark" } };
  await mount(engine);
  await openPhone(engine);
  const target = { deviceId: "A-1", platform: "ios" };
  await openMenu(msg("devices.more"));
  await choose(msg("devices.use_dark"));
  assert.deepEqual(engine.called("deviceTools/act"), [[target, { type: "setAppearance", value: "dark" }]]);
  await press(msg("devices.tools"));
  await press(msg("devices.toggle_reduceMotion"));
  assert.deepEqual(engine.called("deviceTools/act")[1], [target, { type: "setToggle", setting: "reduceMotion", value: true }]);
  engine.refused.set("deviceTools/act", { code: "refused", message: "raw" });
  await press(msg("devices.shake"));
  assert.ok(!document.body.textContent!.includes("raw"));
});

void test("a device whose settings cannot be read says so and reads them again", async () => {
  const engine = new Engine();
  engine.refused.set("deviceTools/detail", { code: "refused", message: "raw" });
  await mount(engine);
  await openPhone(engine);
  await press(msg("devices.tools"));
  shows(msg("devices.tools_failed"));
  engine.refused.clear();
  engine.answers["deviceTools/detail"] = DETAIL;
  await press(msg("devices.retry"));
  assert.ok(labelled(msg("devices.toggle_reduceMotion")));
});

void test("Stop all turns off the devices that run", async () => {
  const engine = new Engine();
  engine.devices = ON;
  engine.answers["deviceHosts/stopAll"] = { failed: [] };
  await mount(engine);
  await press(msg("devices.stop_all"));
  assert.equal(engine.called("deviceHosts/stopAll").length, 1);
});

void test("a link that only reads lists the devices, and can neither open nor stop one", async () => {
  const page = dom.window as unknown as { __APP_ENV__: object };
  const own = page.__APP_ENV__;
  page.__APP_ENV__ = { ...READ_ONLY_ENV, apiUrl: "" };
  const list = new Engine();
  list.devices = ON;
  try {
    await mount(list);
    shows("iPhone 17");
    assert.equal(labelled(msg("devices.stop_all"))?.matches(":disabled"), true);
    for (const each of document.querySelectorAll<HTMLElement>("button:enabled")) React.act(() => each.click());
    await settle();
    assert.equal(labelled(msg("devices.turn_off")), undefined);
    unmount();
    // The tab can keep an open device from before the link lost the permission.
    const kept = new Engine();
    kept.devices = ON;
    await mount(kept, <Pane start="A-1" />);
    shows("iPhone 17");
    assert.equal(labelled(msg("devices.turn_off")), undefined);
    for (const call of ["devices/openScreen", "devices/start", "devices/stop", "deviceHosts/stopAll"])
      assert.deepEqual([...list.called(call), ...kept.called(call)], [], call);
  } finally {
    page.__APP_ENV__ = own;
  }
});

void test("Settings adds and removes another place with devices, and names a wrong field", async () => {
  const engine = new Engine();
  const saved = { id: "mini", kind: "ssh", name: "Mac mini", address: "dev@mini.local" };
  engine.answers["deviceHosts/list"] = [saved];
  engine.devices = { ...READY, hosts: [LOCAL, { ...LOCAL, id: "mini", kind: "ssh", name: "Mac mini", status: "failed", detail: "ssh: refused" }] };
  await mount(engine, <DevicesSection />);
  shows("dev@mini.local");
  assert.equal(document.querySelector("details:not([open]) pre")!.textContent, "ssh: refused");
  shows(msg("devices.source_failed"));
  await openMenu(msg("devices.add_source"));
  await choose(msg("devices.source_kind_ssh"));
  await press(msg("devices.source_save"));
  assert.equal(engine.called("deviceHosts/save").length, 0);
  shows(msg("devices.source_wrong_name"));
  await write(msg("devices.source_name"), "Build box");
  await write(msg("devices.source_address_ssh"), "dev@build.local");
  engine.answers["deviceHosts/testComputer"] = { thisComputer: false, platforms: ["ios"] };
  await press(msg("devices.source_check"));
  shows(msg("devices.source_connected", { platforms: msg("devices.platform_ios") }));
  engine.refused.set("deviceHosts/testComputer", { code: "failed", message: "raw" });
  await press(msg("devices.source_check"));
  shows(msg("devices.source_unreachable"));
  engine.refused.set("deviceHosts/save", { code: "invalid", reason: "address", message: "raw" });
  await press(msg("devices.source_save"));
  shows(msg("devices.source_wrong_address"));
  engine.refused.clear();
  await press(msg("devices.source_save"));
  const [input] = engine.called("deviceHosts/save").at(-1) as [Record<string, unknown>];
  assert.deepEqual([input.kind, input.name, input.address], ["ssh", "Build box", "dev@build.local"]);
  await openMenu(msg("devices.source_actions", { name: "Mac mini" }));
  await choose(msg("devices.source_remove"));
  await press(msg("devices.source_remove"));
  assert.deepEqual(engine.called("deviceHosts/remove"), [["mini"]]);
});

void test("the token of a place with devices can stay in a secret source", async () => {
  const engine = new Engine();
  engine.answers["deviceHosts/list"] = [];
  engine.answers["secretSources/list"] = { sources: [{ id: "s1", name: "Work", account: "team.test", uses: [] }] };
  await mount(engine, <DevicesSection />);
  await openMenu(msg("devices.add_source"));
  await choose(msg("devices.source_kind_simlock"));
  await write(msg("devices.source_name"), "Lab");
  await write(msg("devices.source_address_simlock"), "https://devices.example.test");
  const source = [...document.querySelectorAll<HTMLElement>("[role=radio]")].find(
    (el) => el.textContent === msg("secret_sources.from_source"),
  );
  assert.ok(source, "the source can be chosen");
  React.act(() => source.click());
  await settle();
  await press(msg("devices.source_save"));
  shows(msg("devices.source_wrong_token"));
  assert.equal(engine.called("deviceHosts/save").length, 0);
  const place = document.querySelector<HTMLInputElement>(`input[aria-label="${msg("secret_sources.reference")}"]`);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(place, "op://vault/lab/token");
    place!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await press(msg("devices.source_save"));
  const [input] = engine.called("deviceHosts/save").at(-1) as [Record<string, unknown>];
  assert.deepEqual(input.token, { provider: "s1", reference: "op://vault/lab/token" });
});

const opened = (id: string) => ({
  tool: "mcp__t3-code__device_open",
  status: "done",
  payload: { result: { device: { id } } },
});
let intoTab: string[] = [];
function Chat({ live, calls }: { live: boolean; calls: object[] }) {
  const last = useAgentDevices("chat-1", live, calls as never);
  return (
    <FloatingDevice
      chatId="chat-1"
      opened={last}
      onOpenTab={(id) => {
        intoTab.push(id);
        return true;
      }}
    />
  );
}

void test("the device that an agent opens floats over its chat with the notice, and moves into the tab", async () => {
  const engine = new Engine();
  engine.devices = ON;
  intoTab = [];
  const calls = [opened("A-1")];
  await mount(engine, <Chat live calls={calls} />);
  shows(msg("devices.agent_drives"));
  assert.equal(engine.called("devices/openScreen").length, 1);
  await press(msg("devices.float_to_tab"));
  assert.deepEqual(intoTab, ["A-1"]);
  assert.equal(labelled(msg("devices.float_close")), undefined);
});

void test("the open device tells that an agent uses it only while the turn is live", async () => {
  const engine = new Engine();
  engine.devices = ON;
  let end = () => {};
  const calls = [opened("A-1")];
  function Both() {
    const [live, setLive] = React.useState(true);
    end = () => setLive(false);
    useAgentDevices("chat-1", live, calls as never);
    return <Pane />;
  }
  await mount(engine, <Both />);
  await press(msg("devices.start_named", { name: "iPhone 17" })).catch(async () => {
    const row = [...document.querySelectorAll<HTMLElement>("button")].find((el) => el.textContent!.includes("iPhone 17"))!;
    React.act(() => row.click());
    await settle();
  });
  shows(msg("devices.agent_drives"));
  React.act(() => end());
  await settle();
  assert.ok(!document.body.textContent!.includes(msg("devices.agent_drives")));
});

void test("two tabs show two devices at the same time", async () => {
  const engine = new Engine();
  engine.devices = { ...READY, devices: [{ ...PHONE, state: "on" }, { ...PHONE, id: "B-2", name: "iPad", state: "on" }] };
  const tab = (id: string) => ({ id: `devices-${id}`, kind: "devices", ref: id, pinned: false, preview: false });
  const ctx = { chatKey: null, setTabRef() {} };
  await mount(
    engine,
    <>
      <devicesTab.Body ctx={ctx as never} tab={tab("A-1") as never} active />
      <devicesTab.Body ctx={ctx as never} tab={tab("B-2") as never} active />
    </>,
  );
  assert.deepEqual(
    engine.called("devices/openScreen").map(([target]) => (target as { deviceId: string }).deviceId).sort(),
    ["A-1", "B-2"],
  );
});

void test("the floating window stays inside the view and keeps a usable size", async () => {
  const { insideView } = await import("@/features/devices/components/FloatingDevice");
  const view = { width: 800, height: 600 };
  assert.deepEqual(insideView({ x: 900, y: -50, width: 320, height: 420 }, view), { x: 468, y: 12, width: 320, height: 420 });
  assert.deepEqual(insideView({ x: 0, y: 0, width: 10, height: 10 }, view), { x: 12, y: 12, width: 240, height: 280 });
});

void test("a hidden pane stops the live screen of the open device, and a shown pane starts it again", async () => {
  const engine = new Engine();
  engine.devices = READY;
  await mount(engine);
  await openPhone(engine);
  assert.ok(engine.streams.has("devices/openScreen"));
  await React.act(async () => showPane(false));
  await settle();
  assert.ok(!engine.streams.has("devices/openScreen"), "no video for a pane that nobody sees");
  await React.act(async () => showPane(true));
  await settle();
  assert.ok(engine.streams.has("devices/openScreen"));
  assert.equal(engine.called("devices/openScreen").length, 2);
});

void test("an old helper program is updated and its version read again, and a refusal says so", async () => {
  const engine = new Engine();
  const tools = {
    hub: { installedVersions: ["1.0.0"], runningVersion: "1.0.0", requiredVersion: "2.0.0" },
    agent: { installedVersions: ["3.0.0"], runningVersion: null, requiredVersion: "3.0.0" },
  };
  engine.devices = { ...READY, toolsUpdate: true, hosts: [{ ...LOCAL, tools }] };
  await mount(engine, <DevicesSection />);
  shows(msg("devices.version_old", { now: "1.0.0", needed: "2.0.0" }));
  shows(msg("devices.version_now", { now: "3.0.0" }));
  await press(msg("devices.versions_check"));
  assert.equal(engine.called("deviceHosts/inspectTools").length, 1);
  await press(msg("devices.version_update"));
  assert.deepEqual(engine.called("deviceHosts/updateTool"), [["hub"]]);
  assert.equal(engine.called("deviceHosts/inspectTools").length, 2);
  engine.refused.set("deviceHosts/updateTool", { code: "refused", message: "raw" });
  await press(msg("devices.version_update"));
  assert.equal(engine.called("deviceHosts/inspectTools").length, 2, "nothing is read after a refusal");
  assert.equal(labelled(msg("devices.version_update"))!.hasAttribute("disabled"), false);
  await React.act(async () => engine.watchDevices({ ...READY, toolsUpdate: false, hosts: [{ ...LOCAL, tools }] }));
  await settle();
  assert.equal(labelled(msg("devices.version_update")), undefined);
});

void test("the outlines of the screen elements are read only while the user shows them", async () => {
  const engine = new Engine();
  engine.answers["deviceTools/detail"] = DETAIL;
  engine.answers["deviceTools/elements"] = [{ label: "Pay", x: 0.1, y: 0.2, width: 0.3, height: 0.1 }];
  await mount(engine);
  await openPhone(engine);
  await press(msg("devices.tools"));
  assert.equal(engine.called("deviceTools/elements").length, 0);
  await press(msg("devices.tools_elements_show"));
  assert.deepEqual(engine.called("deviceTools/elements"), [[{ deviceId: "A-1", platform: "ios" }]]);
  assert.ok(document.querySelector('[title="Pay"]') ?? document.body.textContent!.includes("Pay"));
  await press(msg("devices.tools_elements_show"));
  await settle(2_100);
  assert.equal(engine.called("deviceTools/elements").length, 1, "no more reads after they are hidden");
});
