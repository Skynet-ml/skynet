/*
 * Mounts the Devices tab and the Devices section of Settings in jsdom. devices-tab.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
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
const { DevicesSection, useDevicePictures } = await import("@/features/devices");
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

const PHONE = { id: "A-1", name: "iPhone 17", version: "iOS 26.2", platform: "ios", physical: false, state: "off" };
const READY = {
  enabled: true,
  status: "ready",
  devices: [PHONE],
  platforms: [{ platform: "ios", gap: null }, { platform: "android", gap: "android_sdk" }],
  agentsAllowed: false,
};
const OFF = { ...READY, enabled: false, status: "off", devices: [], platforms: [] };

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
    if (name !== "devices/watch" && name !== "devices/openScreen")
      return Response.json({ result: this.answers[name] ?? null });
    const stream = new ReadableStream<Uint8Array>({
      start: (controller) => void this.streams.set(name, controller),
    });
    if (name === "devices/watch") this.push(name, { type: "value", value: this.devices });
    else this.push(name, { type: "session", id: "s1" });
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
function Pane() {
  const [ref, setRef] = React.useState<string | null>(null);
  const ctx = { chatKey: null, setTabRef: (_: string, next: string | null) => setRef(next) };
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

test("the tab turns device support on, starts a device and shows its live screen", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  decoded = [];
  const host = await mount(engine);
  assert.equal(engine.called("devices/setUp").length, 1);
  await React.act(async () => engine.watchDevices(READY));
  await settle();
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

test("the buttons and keys go to the device in their order", async () => {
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

test("a picture of the screen goes to the message", async () => {
  const engine = new Engine();
  engine.answers["devices/picture"] = { mimeType: "image/png", base64: btoa("png") };
  await mount(engine);
  await openPhone(engine);
  await press(msg("devices.picture"));
  assert.deepEqual(pictures.map(({ name, type, size }) => [name, type, size]), [["iPhone 17.png", "image/png", 3]]);
});

test("a screen that ends says so, and Connect again opens it again", async () => {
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

test("video that this browser cannot show ends as a lost connection, not as an empty screen", async () => {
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

test("an Android emulator that gets another id stays open", async () => {
  const engine = new Engine();
  const emulator = { id: "avd:Pixel", name: "Pixel 9", version: "Android 16", platform: "android", physical: false, state: "off" };
  engine.devices = { ...READY, devices: [emulator] };
  engine.answers["devices/start"] = { deviceId: "emulator-5554" };
  await mount(engine);
  await press(msg("devices.start_named", { name: "Pixel 9" }));
  await React.act(async () => engine.watchDevices({ ...READY, devices: [{ ...emulator, id: "emulator-5554", state: "on" }] }));
  await settle();
  assert.deepEqual(engine.called("devices/openScreen"), [[{ deviceId: "emulator-5554", platform: "android" }]]);
});

test("the tab shows a failed search and tries again, and an empty list leads to Settings", async () => {
  const engine = new Engine();
  engine.devices = OFF;
  engine.refused.set("devices/setUp", { code: "refused", message: "npm failed" });
  await mount(engine);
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

test("Settings lists the devices and changes what agents may do, without a set up by itself", async () => {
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

test("nothing shows while the engine is off", async () => {
  const engine = new Engine();
  engine.state = "off";
  const host = await mount(engine, <><Pane /><DevicesSection /></>);
  assert.equal(host.textContent, "null/null");
  assert.deepEqual(engine.calls, []);
});
