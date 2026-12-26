/*
 * Takes the network away in jsdom and gives it back, with the real game on a fake canvas.
 * offline-screen.render.test.ts runs this file through jiti inside `npm run test:unit`.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 *
 * jsdom has no showModal, so the stubs below stand in for it. They move the focus and send
 * the close event as a browser does. The inert page is the browser's own work, and this file
 * does not prove it.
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
let focusBefore: HTMLElement | null = null;
let whenIdle: (() => void) | null = null;
const lost: unknown[] = [];
process.on("unhandledRejection", (reason) => lost.push(reason));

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
view.requestIdleCallback = (run: () => void) => {
  whenIdle = run;
  return 1;
};
view.cancelIdleCallback = () => {
  whenIdle = null;
};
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
    focusBefore = dom.window.document.activeElement as HTMLElement;
    this.setAttribute("open", "");
    this.focus();
  },
  close(this: HTMLDialogElement) {
    if (!this.hasAttribute("open")) return;
    this.removeAttribute("open");
    focusBefore?.focus();
    queueMicrotask(() => this.dispatchEvent(new dom.window.Event("close")));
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
const { PopoverAnchor } = (await import("radix-ui")).Popover;
const { OfflineScreen } = await import("./offline-screen");
const { ColumnHeader, useColumnFilters } = await import("@/shared/ui/excel-filter");
const { Popover, PopoverContent } = await import("@/shared/ui/primitives/popover");
const page = await import("./offline-page");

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
  whenIdle = null;
  lost.length = 0;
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

type Load = React.ComponentProps<typeof OfflineScreen>["load"];

/** Show the app and load the page, unless the browser stays busy. */
async function mount({
  load,
  busy = false,
  extra,
}: { load?: Load; busy?: boolean; extra?: React.ReactNode } = {}) {
  await React.act(async () =>
    root.render(
      <>
        <App />
        {extra}
        <OfflineScreen load={load} />
      </>,
    ),
  );
  if (busy) return;
  await React.act(async () => whenIdle!());
  // The import of the page takes a few turns of the event loop.
  for (let i = 0; i < 5; i++)
    await React.act(async () => new Promise((done) => setImmediate(done)));
}

/** An open Radix popover of the app with a text field. */
function OpenPopover({ focusOutside = false }: { focusOutside?: boolean }) {
  const [open, setOpen] = React.useState(true);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverAnchor asChild>
        <input id="anchor" />
      </PopoverAnchor>
      <PopoverContent onOpenAutoFocus={(event) => focusOutside && event.preventDefault()}>
        <input id="inside" />
      </PopoverContent>
    </Popover>
  );
}

/** A table column of the app with its filter. */
function FilterColumn() {
  const { filters, setColumnFilter, openFilter, setOpenFilter } = useColumnFilters();
  return (
    <table>
      <thead>
        <tr>
          <ColumnHeader
            label="Status"
            sortKey="status"
            currentSort="status"
            sortDir="asc"
            onSort={() => {}}
            filterCol="status"
            filterOptions={[
              { value: "done", label: "Done" },
              { value: "failed", label: "Failed" },
            ]}
            filters={filters}
            onFilter={setColumnFilter}
            openFilter={openFilter}
            setOpenFilter={setOpenFilter}
          />
        </tr>
      </thead>
    </table>
  );
}

/** Send the events of a mouse press or a tap, in the order of a browser. */
async function tap(target: Element): Promise<void> {
  await React.act(async () => {
    for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "click"]) {
      target.dispatchEvent(new dom.window.MouseEvent(type, { bubbles: true, cancelable: true }));
    }
  });
}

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

for (const focusOutside of [false, true]) {
  const place = focusOutside ? "in the field beside it" : "in it";
  void test(`an open popover with the focus ${place} stays open and keeps its text`, async () => {
    await mount({ extra: <OpenPopover focusOutside={focusOutside} /> });
    const field = document.querySelector<HTMLInputElement>("#inside")!;
    const focused = focusOutside ? document.querySelector<HTMLInputElement>("#anchor")! : field;
    // Radix starts to listen for a focus outside after a timer.
    await wait(0);
    if (focusOutside) {
      // The app holds the popover open while its own field has the focus.
      const hold = (event: Event) => event.stopPropagation();
      window.addEventListener("focusin", hold, true);
      focused.focus();
      window.removeEventListener("focusin", hold, true);
    }
    assert.ok(document.activeElement === focused);
    field.value = "half a name";

    await network(false);
    await wait(1000);
    assert.ok(document.activeElement === dialog());
    assert.ok(document.querySelector("#inside") === field, "closed by the page");
    await React.act(async () => {
      dialog()!.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true }));
      mock.timers.tick(0);
    });
    assert.ok(document.querySelector("#inside") === field, "closed by a press on the page");

    await network(true);
    await wait(1000);
    await wait(0);
    assert.ok(!dialog());
    assert.ok(document.activeElement === focused);
    assert.ok(document.querySelector("#inside") === field, "closed by the return of the focus");
    assert.equal(field.value, "half a name");
  });
}

void test("an open column filter keeps its ticks under a press on the page", async () => {
  await mount({ extra: <FilterColumn /> });
  await tap(document.querySelector('[aria-label="Filter Status column"]')!);
  const tick = [...document.querySelectorAll<HTMLInputElement>("label input")].at(-1)!;
  await React.act(async () => tick.click());
  assert.equal(tick.checked, false);

  await network(false);
  await wait(1000);
  await tap(dialog()!);
  assert.ok(tick.isConnected, "closed by a press on the page");
  await play(3);
  await network(true);
  await wait(1000);
  // The press started a run, so the page waits for its button.
  const back = [...dialog()!.querySelectorAll("button")].find((button) =>
    /^Back to/.test(button.textContent!),
  )!;
  await tap(back);
  assert.ok(!dialog());
  assert.ok(tick.isConnected, "closed by a press on the button");
  assert.equal(tick.checked, false);

  await tap(document.body);
  assert.ok(!tick.isConnected, "the app hears its own presses again");
});

void test("a page that the browser closes opens again, and its own close stays closed", async () => {
  await mount();
  await network(false);
  await wait(1000);
  const element = dialog()!;
  assert.equal(element.getAttribute("closedby"), "none");
  await React.act(async () => {
    element.close();
    // Until the page is back, the keys belong to the app.
    document.body.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "k", bubbles: true }),
    );
  });
  assert.deepEqual(appKeys, ["k"]);
  assert.ok(element.open);
  assert.ok(document.activeElement === element);

  const reopened = mock.method(dom.window.HTMLDialogElement.prototype, "showModal");
  await network(true);
  await wait(1000);
  await wait(0);
  assert.ok(!dialog());
  assert.ok(!element.open);
  assert.equal(reopened.mock.callCount(), 0);
});

void test("the page loads when the browser is idle, and before that the text stands alone", async () => {
  let loads = 0;
  const load = async () => {
    loads++;
    return page;
  };
  await mount({ load, busy: true });
  await wait(60_000);
  assert.equal(loads, 0);

  await network(false);
  await wait(1000);
  assert.ok(dialog()?.open);
  assert.ok(!dialog()!.querySelector("canvas"));
  assert.match(dialog()!.textContent!, /No internet/);
  await React.act(async () => whenIdle!());
  assert.equal(loads, 0);
  assert.equal((await press("Escape")).defaultPrevented, true);

  await network(true);
  await wait(1000);
  await wait(0);
  assert.ok(!dialog());
  assert.equal(loads, 1);
  await network(false);
  await wait(1000);
  assert.ok(dialog()!.querySelector("canvas"));
  assert.equal(loads, 1);
});

void test("a failed load runs again when the connection returns, or after a minute", async () => {
  let loads = 0;
  const load = async () => {
    if (++loads < 3) throw new Error("no chunk");
    return page;
  };
  await mount({ load });
  assert.equal(loads, 1);
  await network(false);
  await wait(1000);
  assert.ok(!dialog()!.querySelector("canvas"));
  await wait(120_000);
  assert.equal(loads, 1);

  await network(true);
  await wait(1000);
  await wait(0);
  assert.equal(loads, 2);
  await wait(59_000);
  assert.equal(loads, 2);
  await wait(1000);
  assert.equal(loads, 3);
  await network(false);
  await wait(1000);
  assert.ok(dialog()!.querySelector("canvas"));
  assert.deepEqual(lost, []);
});

/** Play until the fish hits something. */
async function playToTheEnd(): Promise<HTMLButtonElement> {
  await press(" ", "Space");
  for (let i = 0; i < 200; i++) {
    const again = dialog()!.querySelector<HTMLButtonElement>('button[aria-label="Play again"]');
    if (again) return again;
    await play(60);
  }
  throw new Error("the run did not end");
}

void test("the focus stays in the page after a restart", async () => {
  await mount();
  await network(false);
  await wait(1000);
  for (const restart of [
    (button: HTMLElement) => React.act(async () => button.click()),
    (button: HTMLElement) => press("ArrowUp", "ArrowUp", button),
  ]) {
    const button = await playToTheEnd();
    await play(120);
    button.focus();
    await restart(button);
    await play(1);
    assert.ok(!button.isConnected);
    assert.ok(document.activeElement === dialog());
  }
});

void test("the canvas follows the size of a pixel", async () => {
  await mount();
  await network(false);
  await wait(1000);
  const canvas = dialog()!.querySelector("canvas")!;
  assert.equal(canvas.width, 600);
  try {
    Object.defineProperty(view, "devicePixelRatio", { configurable: true, value: 2 });
    await React.act(async () => void window.dispatchEvent(new dom.window.Event("resize")));
    assert.equal(canvas.width, 1200);
  } finally {
    Object.defineProperty(view, "devicePixelRatio", { configurable: true, value: 1 });
  }
});
