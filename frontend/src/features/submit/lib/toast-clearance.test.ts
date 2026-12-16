import assert from "node:assert/strict";
import test from "node:test";

import { watchToastClearance } from "./toast-clearance.ts";

type Entry = { boundingClientRect: { height: number; bottom: number }; rootBounds: { bottom: number } };

test("the footer is marked only while a corner toast would cover it", () => {
  let notify: (entries: Entry[]) => void = () => {};
  let disconnected = false;
  globalThis.IntersectionObserver = class {
    constructor(callback: (entries: Entry[]) => void) {
      notify = callback;
    }
    observe() {}
    disconnect() {
      disconnected = true;
    }
  } as unknown as typeof IntersectionObserver;
  let marked = false;
  const footer = {
    toggleAttribute: (_name: string, on: boolean) => (marked = on),
    removeAttribute: () => {
      marked = false;
    },
  } as unknown as Element;
  const at = (bottom: number, height = 40) =>
    notify([{ boundingClientRect: { height, bottom }, rootBounds: { bottom: 712 } }]);

  const stop = watchToastClearance(footer);
  at(400);
  assert.equal(marked, false);
  at(760);
  assert.equal(marked, true);
  at(0, 0);
  assert.equal(marked, false);
  at(760);
  stop();
  assert.equal(marked, false);
  assert.equal(disconnected, true);
});
