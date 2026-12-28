/*
 * Mounts the Mac app's update button in jsdom with a fake preload bridge.
 * update-button.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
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
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  DOMRect: dom.window.DOMRect,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { formatTimeLeft } = await import("@/shared/lib/formatters");
const { UpdateButton, UPDATE_REMINDER_KEY, updateProgressLabel } = await import("./update-button");

type Status = "none" | "downloading" | "ready" | "installing";

type Progress = { received: number; total: number | null; secondsLeft: number | null };

function fakeBridge(initial: Status) {
  let listener: ((status: Status) => void) | null = null;
  let progressListener: ((progress: Progress | null) => void) | null = null;
  const bridge = {
    updateProgress: async (): Promise<Progress | null> => null,
    onUpdateProgress: (next: (progress: Progress | null) => void) => {
      progressListener = next;
      return () => {
        progressListener = null;
      };
    },
    pushProgress: (progress: Progress | null) => progressListener?.(progress),
    installs: 0,
    updateStatus: async () => initial,
    installUpdate: async () => {
      bridge.installs += 1;
    },
    onUpdateStatus: (next: (status: Status) => void) => {
      listener = next;
      return () => {
        listener = null;
      };
    },
    push: (status: Status) => listener?.(status),
    get subscribed() {
      return listener !== null;
    },
  };
  (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop = bridge;
  return bridge;
}

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <UpdateButton />
      </TooltipProvider>,
    );
  });
  return {
    container,
    unmount: () => {
      React.act(() => root.unmount());
      container.remove();
    },
  };
}

afterEach(() => {
  delete (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop;
  dom.window.localStorage.clear();
});
after(() => dom.window.close());

void test("the web app, with no bridge, shows nothing", async () => {
  const view = await mount();
  try {
    assert.equal(view.container.innerHTML, "");
  } finally {
    view.unmount();
  }
});

void test("no update shows nothing", async () => {
  fakeBridge("none");
  const view = await mount();
  try {
    assert.equal(view.container.innerHTML, "");
  } finally {
    view.unmount();
  }
});

void test("a ready update shows the button, and a click installs it", async () => {
  const bridge = fakeBridge("ready");
  const view = await mount();
  try {
    const button = view.container.querySelector<HTMLButtonElement>("button[aria-label='Update']");
    assert.ok(button);
    await React.act(async () => button.click());
    assert.equal(bridge.installs, 1);
  } finally {
    view.unmount();
  }
});

void test("the status follows pushed changes", async () => {
  const bridge = fakeBridge("none");
  const view = await mount();
  try {
    await React.act(async () => bridge.push("downloading"));
    assert.ok(
      view.container.querySelector("button[aria-disabled='true'][aria-label='Downloading update']"),
    );
    await React.act(async () => bridge.push("ready"));
    assert.ok(view.container.querySelector("button[aria-label='Update']"));
    await React.act(async () => bridge.push("installing"));
    assert.ok(
      view.container.querySelector("button[aria-disabled='true'][aria-label='Installing update']"),
    );
  } finally {
    view.unmount();
  }
  assert.equal(bridge.subscribed, false, "unmount removes the listener");
});

void test("a stored reminder hides the ready button until its time", async () => {
  fakeBridge("ready");
  dom.window.localStorage.setItem(UPDATE_REMINDER_KEY, String(Date.now() + 60_000));
  const hidden = await mount();
  try {
    assert.equal(hidden.container.querySelector("button"), null);
  } finally {
    hidden.unmount();
  }

  dom.window.localStorage.setItem(UPDATE_REMINDER_KEY, String(Date.now() - 1));
  const shown = await mount();
  try {
    assert.ok(shown.container.querySelector("button[aria-label='Update']"));
  } finally {
    shown.unmount();
  }
});

void test("Remind me in one hour hides the button, stores the time, and shows it again after an hour", async () => {
  fakeBridge("ready");
  const realSetTimeout = dom.window.setTimeout;
  const realNow = Date.now;
  const timers: Array<{ fn: () => void; ms: number }> = [];
  dom.window.setTimeout = ((fn: () => void, ms: number) => {
    timers.push({ fn, ms });
    return timers.length;
  }) as typeof dom.window.setTimeout;
  const view = await mount();
  try {
    const button = view.container.querySelector("button[aria-label='Update']");
    assert.ok(button);
    await React.act(async () => {
      button.dispatchEvent(
        new dom.window.MouseEvent("contextmenu", { bubbles: true, clientX: 5, clientY: 5 }),
      );
    });
    const item = [...document.querySelectorAll<HTMLElement>("[role='menuitem']")].find(
      (el) => el.textContent === "Remind me in one hour",
    );
    assert.ok(item, "the context menu has the reminder item");
    const before = Date.now();
    await React.act(async () => item.click());
    assert.equal(view.container.querySelector("button"), null);
    const stored = Number(dom.window.localStorage.getItem(UPDATE_REMINDER_KEY));
    assert.ok(stored >= before + 3_600_000 && stored <= Date.now() + 3_600_000);
    const timer = timers.find((t) => t.ms > 3_500_000);
    assert.ok(timer, "a timer waits for the reminder time");
    Date.now = () => realNow() + 3_700_000;
    await React.act(async () => timer.fn());
    assert.ok(view.container.querySelector("button[aria-label='Update']"));
  } finally {
    Date.now = realNow;
    dom.window.setTimeout = realSetTimeout;
    view.unmount();
  }
});

void test("the tooltip text gives the size and the time left", () => {
  const base = { received: 12_000_000, total: 40_000_000 };
  assert.equal(
    updateProgressLabel({ ...base, secondsLeft: 95 }, "en"),
    "Downloading update: 12 MB of 40 MB (30%) · about 2 min left",
  );
  assert.equal(
    updateProgressLabel({ ...base, secondsLeft: null }, "en"),
    "Downloading update: 12 MB of 40 MB (30%)",
  );
  assert.equal(
    updateProgressLabel({ received: 40_000_000, total: 40_000_000, secondsLeft: 0 }, "en"),
    "Downloading update: 40 MB of 40 MB (100%)",
  );
  assert.equal(updateProgressLabel({ received: 5, total: null, secondsLeft: null }, "en"), null);
  assert.equal(updateProgressLabel(null, "en"), null);
  assert.equal(formatTimeLeft(12, "en"), "15 sec");
  assert.equal(formatTimeLeft(0, "en"), "5 sec");
  assert.equal(formatTimeLeft(60, "en"), "1 min");
});

void test("the ring fills with the pushed progress", async () => {
  const bridge = fakeBridge("downloading");
  const view = await mount();
  try {
    const ring = () => view.container.querySelectorAll("circle")[1];
    const length = 2 * Math.PI * 6;
    assert.equal(
      Number(ring()?.getAttribute("stroke-dashoffset")),
      length * 0.75,
      "unknown size spins a short arc",
    );
    await React.act(async () => bridge.pushProgress({ received: 30, total: 40, secondsLeft: 3 }));
    assert.equal(Number(ring()?.getAttribute("stroke-dashoffset")), length * 0.25);
    await React.act(async () => bridge.pushProgress(null));
    assert.equal(Number(ring()?.getAttribute("stroke-dashoffset")), length * 0.75);
  } finally {
    view.unmount();
  }
});
