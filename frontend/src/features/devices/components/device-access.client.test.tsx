/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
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
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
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
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// The menu and the select ask for these; jsdom has no pointer capture.
Object.assign(dom.window.Element.prototype, {
  scrollIntoView: () => {},
  hasPointerCapture: () => false,
  setPointerCapture: () => {},
  releasePointerCapture: () => {},
});
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");
testWindow.__APP_ENV__ = { localMode: true };

let state = "ready";
let answer: (method: string, args: unknown[]) => { status?: number; body: unknown };
/** The other routes of the backend, by path. */
let routes: Record<string, unknown> = {};
let calls: Array<{ method: string; args: unknown[] }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  const reply = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  if (pathname === "/local/engine/status") return reply({ state, message: "" });
  if (pathname.startsWith("/local/engine/sessions/")) {
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    calls.push({ method: pathname.split("/").at(-1)!, args });
    return reply({ result: null });
  }
  if (!pathname.startsWith("/local/engine/v1/"))
    return pathname in routes ? reply(routes[pathname]) : reply({ detail: "no" }, 404);
  const method = pathname.replace("/local/engine/v1/", "");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  // The app follows the chats from everywhere, so this is no call of the parts under test.
  if (method !== "threads/watch") calls.push({ method, args });
  const lines = method === "threads/watch" ? [{ type: "value", value: [] }] : streams[method];
  if (lines)
    return new Response(
      new ReadableStream({
        start(stream) {
          const send = (line: unknown) => stream.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`));
          for (const line of lines) send(line);
          tell[method] = (value) => send({ type: "value", value });
        },
      }),
    );
  const { body, status } = answer(method, args);
  return reply(body, status);
}) as typeof fetch;

/** The first lines of the streamed methods, and a way to send one more value. */
let streams: Record<string, unknown[]> = {};
const tell: Record<string, (value: unknown) => void> = {};

let toasts: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toasts.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { DeviceMenu } = await import("./DeviceMenu");
const { DeviceProjectAccess } = await import("./DeviceProjectAccess");
const { DevicesPane } = await import("./DevicesPane");
const { deviceIsShown, useShownDevice } = await import("../lib/floating-device");
const { sceneCalls, sceneHit } = await import("../lib/device-scene.fake");

after(() => dom.window.close());
let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  document.body.replaceChildren();
  dom.window.localStorage.clear();
  calls = [];
  toasts = [];
  routes = {};
  streams = {};
  sceneCalls.length = 0;
  state = "ready";
  testWindow.__APP_ENV__ = { localMode: true };
});

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await settle();
  unmount = () => React.act(async () => root.unmount());
  return container;
}
const named = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=menuitem], [role=option]")].filter(
    (node) => (node.getAttribute("aria-label") ?? node.textContent?.trim()) === name,
  );
const press = async (name: string) => {
  const target = named(name)[0];
  assert.ok(target, name);
  await React.act(async () => target.click());
  await settle();
};
const key = async (target: HTMLElement, name: string) => {
  await React.act(async () => {
    target.focus();
    target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: name, bubbles: true }));
  });
  await settle();
};

/** Waits for something that comes after more than one answer. */
async function until(ready: () => unknown) {
  for (let i = 0; i < 100 && !ready(); i++) await settle();
}

const noop = () => {};
const controls = {
  settings: null,
  failed: false,
  open: noop,
  act: async () => {},
} as unknown as React.ComponentProps<typeof DeviceMenu>["controls"];
const menu = (over: Partial<React.ComponentProps<typeof DeviceMenu>>) => (
  <DeviceMenu
    controls={controls}
    disabled={false}
    view3d={false}
    onView3d={noop}
    onRestoreView={noop}
    keyboard={null}
    onKeyboard={noop}
    fold={null}
    folding={false}
    onFold={noop}
    onFloat={noop}
    {...over}
  />
);
const openMenu = async () => {
  const trigger = document.querySelector<HTMLElement>("button")!;
  await key(trigger, "Enter");
};
const PROJECT = { id: "c1", workspace: { repo_provider: "local", repo_path: "/code/shop" } };

void test("a simulator with a hinge has five positions, and the menu marks the one now", async () => {
  const picked: string[] = [];
  await mount(menu({ hinge: { angle: 90, stand: null }, onPosition: (one) => picked.push(one) }));
  await openMenu();
  await key(named("Fold position")[0]!, "Enter");
  const marked = () =>
    ["Closed", "Half open", "Open", "Standing as a laptop", "Standing as a tent"].filter(
      (name) => named(name)[0]!.getAttribute("aria-current") === "true",
    );
  assert.deepEqual(marked(), ["Half open"]);
  await key(named("Standing as a tent")[0]!, "Enter");
  assert.deepEqual(picked, ["tent"]);
});

void test("a device without a hinge has no positions", async () => {
  await mount(menu({ hinge: null, onPosition: noop }));
  await openMenu();
  assert.ok(document.querySelector('[role="menu"]'));
  assert.equal(named("Fold position").length, 0);
});

async function pick(label: string, option: string) {
  const select = document.querySelector<HTMLElement>(`[role="combobox"][aria-label="${label}"]`);
  assert.ok(select, label);
  await key(select, "ArrowDown");
  await key(named(option)[0]!, "Enter");
}
const LABEL = "Device access in a project";
const chosen = () => document.querySelector(`[role="combobox"][aria-label="${LABEL}"]`)?.textContent;

void test("one project gets its own device access, and gives it back", async () => {
  routes["/agent/conversations"] = [PROJECT];
  answer = (method, args) => {
    const { on } = (args[0] ?? {}) as { on?: boolean | null };
    return { body: { result: { on: true, folder: method === "devices/agentAccess" ? null : on } } };
  };
  await mount(<DeviceProjectAccess />);
  await until(chosen);
  assert.deepEqual(calls[0], { method: "devices/agentAccess", args: ["/code/shop"] });
  const general = chosen();
  await pick(LABEL, msg("settings.browser.access_off"));
  assert.deepEqual(calls.at(-1), {
    method: "devices/setAgentAccess",
    args: [{ on: false, folder: "/code/shop" }],
  });
  assert.equal(chosen(), msg("settings.browser.access_off"));
  await pick(LABEL, general!);
  assert.deepEqual(calls.at(-1)?.args, [{ on: null, folder: "/code/shop" }]);
});

void test("a choice that fails goes back; without a project nothing shows", async () => {
  routes["/agent/conversations"] = [PROJECT];
  answer = (method) =>
    method === "devices/agentAccess"
      ? { body: { result: { on: true, folder: null } } }
      : { status: 500, body: {} };
  await mount(<DeviceProjectAccess />);
  await until(chosen);
  const general = chosen();
  await pick(LABEL, msg("settings.browser.access_off"));
  assert.equal(toasts.length, 1);
  assert.equal(chosen(), general);
  await unmount?.();
  routes["/agent/conversations"] = [];
  assert.equal((await mount(<DeviceProjectAccess />)).textContent, "");
});

/** Opens the pane on one simulator of this computer. */
async function openPane(name: string) {
  const device = { id: "D1", name, platform: "ios", version: "27", state: "on", physical: false, host: "local" };
  streams = {
    "devices/watch": [
      {
        type: "value",
        value: {
          status: "ready",
          enabled: true,
          setUpDone: true,
          agentsAllowed: false,
          devices: [device],
          platforms: [],
          hosts: [{ id: "local", kind: "local", name: "Mac" }],
        },
      },
    ],
    "devices/openScreen": [{ type: "session", id: "s1" }],
  };
  answer = (method) => ({
    body: { result: method === "deviceTools/fold" ? null : { settings: { appearance: "light" } } },
  });
  await mount(<DevicesPane chatId={null} openId="D1" onOpen={noop} active onSettings={noop} />);
  await settle();
}
const screenNow = (orientation: string, hinge?: object) =>
  React.act(async () =>
    tell["devices/openScreen"]!({ type: "screen", width: 900, height: 1200, orientation, ...(hinge && { hinge }) }),
  );
const openPaneMenu = () => key(named(msg("devices.more"))[0]!, "Enter");
const choose = async (name: string) => {
  await openPaneMenu();
  await key(named(name)[0]!, "Enter");
};
const lastScene = (name: string) => sceneCalls.filter(([call]) => call === name).at(-1)?.[1];

void test("the hinge of an open simulator reaches the menu and the 3D body, and a position goes to the device", async () => {
  await openPane("iPhone Duo");
  await openPaneMenu();
  assert.equal(named("Fold position").length, 0);
  await screenNow("portrait", { angle: 90, stand: null });
  await key(named("Fold position")[0]!, "Enter");
  assert.equal(named("Half open")[0]!.getAttribute("aria-current"), "true");
  await key(named("Standing as a laptop")[0]!, "Enter");
  assert.deepEqual(calls.at(-1), { method: "reply", args: [{ type: "fold", position: "laptop" }] });

  await choose(msg("devices.view_3d"));
  assert.equal(lastScene("setAngle"), 90);
  await screenNow("portrait", { angle: 180, stand: null });
  assert.equal(lastScene("setAngle"), 180);
});

void test("fingers, Alt and the wheel turn the 3D body, and only a drag on the screen is a touch", async () => {
  await openPane("iPhone Duo");
  await screenNow("portrait");
  await choose(msg("devices.view_3d"));
  const body = [...document.querySelectorAll<HTMLCanvasElement>('canvas[role="img"]')].at(-1)!;
  body.setPointerCapture = () => {};
  Object.defineProperties(body, { clientWidth: { value: 400 }, clientHeight: { value: 800 } });
  const point = (type: string, pointerId: number, x: number, more: object = {}) =>
    React.act(async () => {
      const event = new window.MouseEvent(type, { bubbles: true, clientX: x, clientY: 10, ...more });
      body.dispatchEvent(Object.assign(event, { pointerId }));
    });
  const wheel = (more: object) =>
    React.act(async () => {
      const event = new window.WheelEvent("wheel", { bubbles: true, cancelable: true, ...more });
      body.dispatchEvent(event);
      assert.equal(event.defaultPrevented, true);
    });
  const moves = () => sceneCalls.filter(([call]) => call === "turn" || call === "zoom");
  const touches = () => calls.filter(({ args }) => (args[0] as { type?: string } | undefined)?.type === "touch");

  await wheel({ deltaX: 30, deltaY: -20 });
  await wheel({ deltaY: 5000 });
  await wheel({ deltaY: -3, deltaMode: 1 });
  await wheel({ deltaY: -20, ctrlKey: true });
  assert.deepEqual(moves(), [["turn", -30, 20], ["turn", -0, -200], ["turn", -0, 48], ["zoom", 0.2]]);

  sceneCalls.length = 0;
  sceneHit.place = { x: 0.5, y: 0.5 };
  await point("pointerdown", 1, 10, { altKey: true });
  await point("pointermove", 1, 15);
  await wheel({ deltaY: 10 });
  await point("pointerup", 1, 15);
  assert.deepEqual(moves(), [["turn", 5, 0]]);
  assert.equal(touches().length, 0);

  // A second finger does not take the drag of the first one.
  await point("pointerdown", 1, 10);
  await point("pointerdown", 2, 90);
  await point("pointerup", 2, 90);
  assert.equal(touches().length, 0);
  await point("pointerup", 1, 10);
  assert.equal(touches().length, 1);

  // The window loses the pointer, so nothing is sent.
  await point("pointerdown", 1, 10);
  await React.act(async () => void window.dispatchEvent(new window.Event("blur")));
  await point("pointerup", 1, 10);
  assert.equal(touches().length, 1);
  sceneHit.place = null;
});

void test("the tablet turns when its keyboard goes on, and cannot turn until it comes off", async () => {
  await openPane("iPad Pro 13-inch (M5)");
  await openPaneMenu();
  assert.equal(named("Attach Magic Keyboard").length, 0);
  await key(named(msg("devices.view_3d"))[0]!, "Enter");
  const rotate = () => named(msg("devices.rotate"))[0] as HTMLButtonElement;
  const turns = () => calls.filter(({ method }) => method === "deviceTools/act").map(({ args }) => args[1]);
  assert.equal(rotate().disabled, false);

  await choose("Attach Magic Keyboard");
  assert.deepEqual(turns(), [{ type: "setOrientation", value: "landscape_right" }]);
  assert.equal(lastScene("setKeyboard"), true);
  assert.equal(rotate().disabled, true);

  await choose("Detach Magic Keyboard");
  assert.equal(lastScene("setKeyboard"), false);
  assert.equal(rotate().disabled, false);
  await choose(msg("devices.view_restore"));
  assert.deepEqual(turns().at(-1), { type: "setOrientation", value: "portrait" });
});

void test("another tablet has no keyboard", async () => {
  await openPane("iPad Air 11-inch (M4)");
  await choose(msg("devices.view_3d"));
  await openPaneMenu();
  assert.ok(document.querySelector('[role="menu"]'));
  assert.equal(named("Attach Magic Keyboard").length, 0);
});

void test("a device of another source counts as shown under the name that an agent gives it", async () => {
  function Shown() {
    useShownDevice("mini/PHONE-1");
    return null;
  }
  await mount(<Shown />);
  assert.equal(deviceIsShown("mini/PHONE-1"), true);
  assert.equal(deviceIsShown("PHONE-1"), true);
  assert.equal(deviceIsShown("1"), false);
});

const { useDeviceFold } = await import("../hooks/use-device-controls");
void test("a fold that ends after the user picked another device does not change that device", async () => {
  let folded = () => {};
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/deviceTools/setFold")) await new Promise<void>((done) => (folded = done));
    return plain(input, init);
  }) as typeof fetch;
  answer = (method, args) => ({
    body: {
      result: { closed: method === "deviceTools/setFold", device: (args[0] as { id: string }).id },
    },
  });
  let now!: ReturnType<typeof useDeviceFold>;
  let show!: (id: string) => void;
  function Probe() {
    const [id, setId] = React.useState("D1");
    show = setId;
    now = useDeviceFold({ id } as unknown as Parameters<typeof useDeviceFold>[0], 1);
    return null;
  }
  try {
    await mount(<Probe />);
    await React.act(async () => now.setClosed(true));
    await React.act(async () => show("D2"));
    await settle();
    assert.deepEqual(now.fold, { closed: false, device: "D2" });
    folded();
    await settle();
    assert.deepEqual(now.fold, { closed: false, device: "D2" });
  } finally {
    globalThis.fetch = plain;
  }
});
