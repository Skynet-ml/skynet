import assert from "node:assert/strict";
import test from "node:test";

import { watchToastClearance } from "./toast-clearance.ts";

test("the footer is marked only while a corner toast would cover it", () => {
  let moved = () => {};
  let resized = () => {};
  let disconnected = 0;
  const observer = (keep: (callback: () => void) => void) =>
    class {
      constructor(callback: () => void) {
        keep(callback);
      }
      observe() {}
      disconnect() {
        disconnected += 1;
      }
    };
  globalThis.IntersectionObserver = observer((c) => (moved = c)) as unknown as typeof IntersectionObserver;
  globalThis.ResizeObserver = observer((c) => (resized = c)) as unknown as typeof ResizeObserver;
  globalThis.window = { innerHeight: 800 } as unknown as Window & typeof globalThis;
  let rect = { height: 40, bottom: 400 };
  let marked = false;
  const footer = {
    getBoundingClientRect: () => rect,
    toggleAttribute: (_name: string, on: boolean) => (marked = on),
    removeAttribute: () => {
      marked = false;
    },
  } as unknown as Element;
  const at = (bottom: number, height = 40, notify = moved) => {
    rect = { height, bottom };
    notify();
  };

  const stop = watchToastClearance(footer);
  at(400);
  assert.equal(marked, false);
  at(760);
  assert.equal(marked, true);
  at(0, 0, resized);
  assert.equal(marked, false);
  at(760);
  stop();
  assert.equal(marked, false);
  assert.equal(disconnected, 2);
});
