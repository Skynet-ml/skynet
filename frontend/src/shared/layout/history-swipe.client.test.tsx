/*
 * node --test cannot load .tsx, so history-swipe.render.test.ts runs this
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><main><p>text</p></main></body></html>", {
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
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { useRouter } = await import("next/navigation");
const { HistorySwipe } = await import("./history-swipe");

after(() => dom.window.close());

const signals = { begin: () => {}, end: () => {} };
const trackpad = {
  onBegin: (listener: () => void) => ((signals.begin = listener), () => void (signals.begin = () => {})),
  onEnd: (listener: () => void) => ((signals.end = listener), () => void (signals.end = () => {})),
  zoom: () => 1,
};
const went: string[] = [];
// eslint-disable-next-line react-hooks/rules-of-hooks -- the fixture gives one plain object
const router = useRouter();
router.back = () => void went.push("back");
router.forward = () => void went.push("forward");
const text = document.querySelector("p")!;

beforeEach(() => {
  went.length = 0;
  Object.assign(dom.window, {
    skynetDesktop: { trackpad },
    navigation: Object.assign(new dom.window.EventTarget(), { canGoBack: true, canGoForward: true }),
  });
});

async function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () => root.render(<HistorySwipe />));
  return {
    mark: () => container.querySelector("[data-history-swipe]")?.getAttribute("data-history-swipe") ?? null,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

/** One touch of two fingers: these moves, then the fingers leave. */
async function swipe(moves: Array<[number, number]>, on: Element = text, more: Record<string, unknown> = {}, end = true) {
  await React.act(async () => {
    signals.begin();
    for (const [deltaX, deltaY] of moves) {
      const event = new dom.window.WheelEvent("wheel", { deltaX, deltaY, bubbles: true, composed: true, shiftKey: more.shiftKey === true });
      Object.assign(event, { wheelDeltaX: more.notch ? -deltaX : deltaX * -3, wheelDeltaY: deltaY * -3 });
      on.dispatchEvent(event);
    }
    if (end) signals.end();
  });
}

const right: Array<[number, number]> = [[-50, 2], [-41, 1], [-60, 0]];
const left: Array<[number, number]> = [[50, 2], [41, 1], [60, 0]];

void test("fingers to the right go back, to the left go forward, and only when they leave", async () => {
  const view = await mount();
  try {
    await swipe(right, text, {}, false);
    assert.equal(view.mark(), "back");
    assert.deepEqual(went, []);
    await React.act(async () => signals.end());
    assert.equal(view.mark(), "done");
    await swipe(left);
    assert.deepEqual(went, ["back", "forward"]);
  } finally {
    await view.unmount();
  }
  await swipe(right);
  assert.deepEqual(went, ["back", "forward"], "nothing listens after the page closes");
});

void test("a short swipe, a vertical scroll, Shift and a tilted wheel change nothing", async () => {
  const view = await mount();
  try {
    await swipe([[-50, 0], [-41, 0]]);
    await swipe([[-50, 2], [-41, 1], [60, 0]]);
    await swipe([[-4, 9], [-90, 2], [-90, 2]]);
    await swipe([[-20, 4], [-30, 90], [-90, 1]]);
    await swipe(right, text, { shiftKey: true });
    await swipe([[-120, 0], [-120, 0]], text, { notch: true });
    assert.deepEqual(went, []);
  } finally {
    await view.unmount();
  }
});

void test("the run-out of the scroll decides once, and does not add to the swipe", async () => {
  const view = await mount();
  try {
    const slow = Array.from({ length: 12 }, (_, index): [number, number] => [-30 * 0.9 ** index, 0]);
    await swipe([[-30, 0], ...slow]);
    assert.deepEqual(went, ["back"]);
    await swipe([[-10, 0], ...slow.map(([x]): [number, number] => [x / 2, 0])]);
    assert.deepEqual(went, ["back"], "the fingers alone did not go far enough");
  } finally {
    await view.unmount();
  }
});

void test("a wide table, a dialog, a chart and an empty history keep the gesture", async () => {
  const view = await mount();
  const inside = (make: (box: HTMLElement) => void) => {
    const box = document.querySelector("main")!.appendChild(document.createElement("div"));
    make(box);
    return box.appendChild(document.createElement("p"));
  };
  try {
    const wide = inside((box) => {
      box.style.overflowX = "auto";
      Object.defineProperty(box, "scrollWidth", { value: 900 });
    });
    await swipe(right, wide);
    await swipe(right, inside((box) => box.setAttribute("role", "dialog")));
    await swipe(right, inside((box) => box.setAttribute("data-own-wheel", "")));
    (dom.window as unknown as { navigation: { canGoBack: boolean } }).navigation.canGoBack = false;
    await swipe(right);
    assert.deepEqual(went, []);
    assert.equal(view.mark(), null);
    await swipe(left);
    assert.deepEqual(went, ["forward"]);
  } finally {
    await view.unmount();
  }
});

void test("a browser keeps its own gesture", async () => {
  Object.assign(dom.window, { skynetDesktop: undefined });
  const view = await mount();
  try {
    await swipe(right);
    assert.deepEqual(went, []);
  } finally {
    await view.unmount();
  }
});
