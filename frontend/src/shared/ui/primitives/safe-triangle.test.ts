import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { JSDOM } from "jsdom";

import { guardSubmenu } from "./safe-triangle.ts";

const dom = new JSDOM(
  `<div id="menu"><div id="row"></div><div id="next"></div></div>
   <div id="sub" aria-labelledby="row" data-state="open"><div id="choice"></div></div>`,
);
Object.assign(globalThis, { document: dom.window.document, window: dom.window });
const el = (id: string) => dom.window.document.getElementById(id)!;

let now = 0;
let cleanup: (() => void) | undefined;

/** Send one mouse event and tell whether the page below the window saw it. */
function send(type: string, id: string, x: number, y: number, ms: number, to?: string) {
  now += ms;
  let seen = false;
  const event = new dom.window.MouseEvent(type, {
    bubbles: true,
    clientX: x,
    clientY: y,
    relatedTarget: to ? el(to) : null,
  });
  Object.defineProperties(event, { pointerType: { value: "mouse" }, timeStamp: { value: now } });
  const see = () => (seen = true);
  dom.window.document.addEventListener(type, see, { once: true });
  el(id).dispatchEvent(event);
  dom.window.document.removeEventListener(type, see);
  return seen;
}

/** Open a 100 by 200 submenu beside a menu that ends at x=100; `side` as Radix names it. */
function open(side: "left" | "right") {
  const left = side === "right" ? 106 : -106;
  el("sub").dataset.side = side;
  el("sub").getBoundingClientRect = () =>
    ({ left, right: left + 100, top: 0, bottom: 200 }) as DOMRect;
  cleanup = guardSubmenu(el("sub"));
}

beforeEach(() => {
  cleanup?.();
  now = 0;
});

void test("a slow move to the submenu hides the rows on its way, in both directions", () => {
  for (const [side, x] of [
    ["right", (step: number) => 50 + step * 5],
    ["left", (step: number) => 50 - step * 5],
  ] as const) {
    open(side);
    send("pointermove", "row", x(-1), 15, 10);
    send("pointermove", "row", x(0), 15, 10);
    assert.equal(send("pointerout", "row", x(1), 28, 200, "next"), false, side);
    // 200 ms for each step: 1.4 s in all, far over the 300 ms of Radix.
    for (let step = 1; step < 8; step++) {
      assert.equal(send("pointermove", "next", x(step), 15 + step * 13, 200), false, side);
    }
    assert.equal(send("pointerout", "next", x(10), 150, 200, "choice"), false);
    assert.equal(send("pointermove", "choice", x(10), 150, 0), true);
    cleanup?.();
  }
});

void test("a move away from the submenu, or straight down, reaches the next row", () => {
  open("right");
  send("pointermove", "row", 40, 15, 10);
  send("pointermove", "row", 50, 15, 10);
  assert.equal(send("pointerout", "row", 45, 32, 16, "next"), true);
  assert.equal(send("pointermove", "next", 45, 32, 0), true);

  send("pointermove", "row", 50, 15, 10);
  assert.equal(send("pointermove", "next", 50, 60, 16), true);
});

void test("a tremble of a few pixels keeps the submenu, a move back does not", () => {
  open("right");
  // No move before the exit: the submenu opened under a pointer at rest.
  assert.equal(send("pointerout", "row", 50, 34, 900, "next"), false);
  assert.equal(send("pointermove", "next", 50, 34, 0), false);
  assert.equal(send("pointermove", "next", 70, 50, 16), false);
  assert.equal(send("pointermove", "next", 67, 50, 16), false);
  assert.equal(send("pointermove", "next", 60, 45, 16), true);
});

void test("a rest on another row lets the pointer take that row", () => {
  open("right");
  send("pointermove", "row", 45, 15, 10);
  send("pointermove", "row", 50, 15, 10);
  assert.equal(send("pointerout", "row", 55, 25, 16, "next"), false);
  assert.equal(send("pointermove", "next", 55, 25, 0), false);
  // Moves with no change of place, as the browser sends them, are still a rest.
  assert.equal(send("pointermove", "next", 55, 25, 250), false);
  assert.equal(send("pointermove", "next", 56, 26, 100), true);
  assert.equal(send("pointermove", "next", 57, 27, 16), true);
});

void test("a closing submenu guards nothing", () => {
  open("right");
  send("pointermove", "row", 45, 15, 10);
  send("pointermove", "row", 50, 15, 10);
  el("sub").dataset.state = "closed";
  assert.equal(send("pointerout", "row", 55, 25, 16, "next"), true);
  el("sub").dataset.state = "open";
});
