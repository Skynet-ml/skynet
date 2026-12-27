import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { afterEach, test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension.
import { whenOnline } from "./when-online.ts";

const real = {
  window: Object.getOwnPropertyDescriptor(globalThis, "window"),
  navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
};

function browser(onLine: boolean): EventTarget {
  const view = new EventTarget();
  Object.defineProperty(globalThis, "window", { configurable: true, value: view });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { onLine } });
  return view;
}

afterEach(() => {
  for (const name of ["window", "navigator"] as const) {
    if (real[name]) Object.defineProperty(globalThis, name, real[name]);
    else Reflect.deleteProperty(globalThis, name);
  }
});

void test("with a network it resolves at once and does not listen", async () => {
  const view = browser(true);
  await whenOnline();
  assert.equal(getEventListeners(view, "online").length, 0);
});

void test("without a network it waits for the online event and then stops listening", async () => {
  const view = browser(false);
  let done = false;
  const wait = whenOnline().then(() => (done = true));
  await new Promise(setImmediate);
  assert.equal(done, false);
  view.dispatchEvent(new Event("online"));
  await wait;
  assert.equal(getEventListeners(view, "online").length, 0);
});
