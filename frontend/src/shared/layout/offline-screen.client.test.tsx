/*
 * Takes the network away in jsdom and gives it back, with the real game on a fake canvas.
 * offline-screen.render.test.ts runs this file through jiti inside `npm run test:unit`.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 *
 * jsdom has no showModal, so the stubs below stand in for it. The inert page and the return
 * of the focus are the browser's own work, and this file does not prove them.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const view = dom.window as unknown as Record<string, unknown>;

let online = true;
let reduced = false;
const frames = new Map<number, (now: number) => void>();
let frameId = 0;
let now = 0;
/** Listeners on the window and the document, less those that were removed. */
let listeners = 0;
let observers = 0;

for (const target of [dom.window, dom.window.document]) {
  const add = target.addEventListener.bind(target) as (...args: unknown[]) => void;
  const remove = target.removeEventListener.bind(target) as (...args: unknown[]) => void;
  target.addEventListener = ((...args: unknown[]) => {
    listeners++;
    add(...args);
  }) as typeof target.addEventListener;
  target.removeEventListener = ((...args: unknown[]) => {
    listeners--;
    remove(...args);
  }) as typeof target.removeEventListener;
}

Object.defineProperty(dom.window.navigator, "onLine", { configurable: true, get: () => online });
Object.defineProperty(dom.window.HTMLElement.prototype, "clientWidth", { get: () => 600 });
const onMotion = new Set<() => void>();
const motionChanged = () => onMotion.forEach((run) => run());
view.matchMedia = (query: string) => ({
  get matches() {
    return query.includes("reduced-motion") && reduced;
  },
  addEventListener(_type: string, run: () => void) {
    if (query.includes("reduced-motion")) onMotion.add(run);
  },
  removeEventListener(_type: string, run: () => void) {
    onMotion.delete(run);
  },
  addListener() {},
  removeListener() {},
});
view.ResizeObserver = class {
  observe() {
    observers++;
  }
  disconnect() {
    observers = 0;
  }
};
view.Path2D = class {};
view.requestAnimationFrame = (run: (now: number) => void) => {
  frames.set(++frameId, run);
  return frameId;
};
view.cancelAnimationFrame = (id: number) => frames.delete(id);
const context = new Proxy({} as Record<string, unknown>, {
  get: (target, name: string) => {
    if (name === "canvas") return { width: 600 };
    if (name === "getImageData") {
      return (_x: number, _y: number, w: number, h: number) => ({
        data: new Uint8ClampedArray(w * h * 4),
      });
    }
    if (name === "measureText") return () => ({ width: 10 });
    if (name === "createLinearGradient") return () => ({ addColorStop() {} });
    return target[name] ?? (() => {});
  },
});
dom.window.HTMLCanvasElement.prototype.getContext = (() => context) as never;
Object.defineProperty(dom.window.document, "fonts", { value: { load: async () => [] } });
Object.assign(dom.window.HTMLDialogElement.prototype, {
  showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  },
  close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  },
});
view.__APP_MESSAGES__ = buildActiveCatalog("en");
Object.assign(globalThis, {
  React,
  window: view,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  requestAnimationFrame: view.requestAnimationFrame,
  cancelAnimationFrame: view.cancelAnimationFrame,
  IS_REACT_ACT_ENVIRONMENT: true,
});
for (const name of Object.getOwnPropertyNames(view)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, { configurable: true, get: () => view[name] });
}
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { OfflineScreen } = await import("./offline-screen");

let root: ReturnType<typeof createRoot>;
let container: HTMLElement;
let appKeys: string[] = [];
let appUnmounts = 0;
let intervals = 0;

/** A page of the app with typed text, and a shortcut on the window as the app has them. */
function App() {
  const [draft, setDraft] = React.useState("");
  React.useEffect(() => {
    const onKey = (event: KeyboardEvent) => void appKeys.push(event.key);
    window.addEventListener("keydown", onKey);
    return () => {
      appUnmounts++;
      window.removeEventListener("keydown", onKey);
    };
  }, []);
  return (
    <>
      <textarea />
      <button id="draft" onClick={() => setDraft("open chat")}>
        {draft}
      </button>
    </>
  );
}

// Compare nodes with ===, because a failed assert.equal on a jsdom node prints for minutes.
const dialog = () => document.querySelector("dialog");
const wait = (ms: number) => React.act(async () => mock.timers.tick(ms));

async function network(on: boolean): Promise<void> {
  online = on;
  await React.act(async () => {
    window.dispatchEvent(new dom.window.Event(on ? "online" : "offline"));
  });
}

async function play(count: number): Promise<void> {
  await React.act(async () => {
    for (let i = 0; i < count; i++) {
      now += 1000 / 60;
      const due = [...frames.values()];
      frames.clear();
      for (const run of due) run(now);
    }
  });
}

async function press(key: string, code = key, target: Element = dialog()!): Promise<KeyboardEvent> {
  const event = new dom.window.KeyboardEvent("keydown", {
    key,
    code,
    bubbles: true,
    cancelable: true,
  });
  await React.act(async () => void target.dispatchEvent(event));
  return event;
}

beforeEach(async () => {
  online = true;
  reduced = false;
  motionChanged();
  appKeys = [];
  appUnmounts = 0;
  intervals = 0;
  now = performance.now();
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const { setInterval: start, clearInterval: stop } = globalThis;
  mock.method(globalThis, "setInterval", (...args: Parameters<typeof start>) => {
    intervals++;
    return start(...args);
  });
  mock.method(globalThis, "clearInterval", (id: Parameters<typeof stop>[0]) => {
    intervals--;
    stop(id);
  });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

const mount = () =>
  React.act(async () =>
    root.render(
      <>
        <App />
        <OfflineScreen />
      </>,
    ),
  );

afterEach(async () => {
  await React.act(async () => root.unmount());
  container.remove();
  mock.restoreAll();
  mock.timers.reset();
});
after(() => dom.window.close());

void test("the app stays mounted under the page and keeps its state and typed text", async () => {
  await mount();
  const field = container.querySelector("textarea")!;
  field.value = "half a sentence";
  await React.act(async () => container.querySelector<HTMLElement>("#draft")!.click());

  await network(false);
  await wait(1000);
  assert.ok(dialog()?.hasAttribute("open"));
  assert.match(dialog()!.textContent!, /No internet/);
  assert.ok(container.querySelector("textarea") === field);

  await network(true);
  await wait(1000);
  await wait(0);
  assert.ok(!dialog());
  assert.equal(appUnmounts, 0);
  assert.ok(container.querySelector("textarea") === field);
  assert.equal(field.value, "half a sentence");
  assert.equal(container.querySelector("#draft")!.textContent, "open chat");
});

void test("a short drop shows nothing", async () => {
  await mount();
  await network(false);
  await wait(900);
  await network(true);
  await wait(5000);
  assert.ok(!dialog());
});

void test("keys go to the game and not to the app, and Escape does not close the page", async () => {
  await mount();
  await network(false);
  await wait(1000);
  const escape = await press("Escape");
  assert.equal(escape.defaultPrevented, true);
  const cancel = new dom.window.Event("cancel", { cancelable: true });
  dialog()!.dispatchEvent(cancel);
  assert.equal(cancel.defaultPrevented, true);
  assert.ok(dialog()?.hasAttribute("open"));
  assert.deepEqual(appKeys, []);

  await network(true);
  await wait(1000);
  await wait(0);
  await press("k", "KeyK", document.body);
  assert.deepEqual(appKeys, ["k"]);
});

void test("a run goes on when the network returns, and the button leaves it", async () => {
  await mount();
  await network(false);
  await wait(1000);
  await press(" ", "Space");
  await play(3);
  await network(true);
  await wait(1000);
  await wait(10_000);
  assert.ok(dialog());
  const back = [...dialog()!.querySelectorAll("button")].find((button) =>
    /^Back to/.test(button.textContent!),
  )!;
  // Space on the button is a press of the button, not a jump.
  assert.equal((await press(" ", "Space", back)).defaultPrevented, false);
  await React.act(async () => back.click());
  assert.ok(!dialog());
});

void test("reduced motion shows the still figure and no game", async () => {
  reduced = true;
  motionChanged();
  await mount();
  await network(false);
  await wait(1000);
  assert.ok(dialog()?.hasAttribute("open"));
  assert.ok(!dialog()!.querySelector("canvas"));
  assert.equal(frames.size, 0);
  assert.ok(dialog()!.querySelector('svg[role="img"]'));
  await network(true);
  await wait(1000);
  await wait(0);
  assert.ok(!dialog());
});

void test("in Hebrew the text is Hebrew and the game still runs from left to right", async () => {
  view.__APP_MESSAGES__ = buildActiveCatalog("he");
  document.documentElement.dir = "rtl";
  try {
    await mount();
    await network(false);
    await wait(1000);
    assert.match(dialog()!.textContent!, /אין חיבור לאינטרנט/);
    assert.equal(dialog()!.querySelector("canvas")!.parentElement!.dir, "ltr");
    assert.equal(dialog()!.dir, "");
  } finally {
    view.__APP_MESSAGES__ = buildActiveCatalog("en");
    document.documentElement.dir = "";
  }
});

void test("the page leaves no listener, timer, observer or frame behind", async () => {
  await mount();
  const before = { listeners, intervals };
  for (let round = 0; round < 2; round++) {
    await network(false);
    await wait(1000);
    assert.ok(listeners > before.listeners);
    assert.equal(intervals, before.intervals + 1);
    assert.equal(frames.size, 1);
    await network(true);
    await wait(1000);
    await wait(0);
    assert.ok(!dialog());
    assert.deepEqual({ listeners, intervals }, before);
    assert.equal(frames.size, 0);
    assert.equal(observers, 0);
  }
});
