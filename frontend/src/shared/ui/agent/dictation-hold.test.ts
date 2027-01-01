import assert from "node:assert/strict";
import { test } from "node:test";

import {
  followPress,
  releaseEnds,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./dictation-hold.ts";

void test("the release ends a take by the mode and the time held", () => {
  assert.equal(releaseEnds("auto", 100), false);
  assert.equal(releaseEnds("auto", 300), true);
  assert.equal(releaseEnds("toggle", 5000), false);
  assert.equal(releaseEnds("hold", 1), true);
});

void test("the letter, a modifier of the shortcut and a lost window each end the press once", () => {
  const target = new EventTarget();
  const held = globalThis as { window?: unknown };
  const before = held.window;
  held.window = target;
  try {
    const press = { code: "KeyD", ctrlKey: false, metaKey: true, altKey: false, shiftKey: false, timeStamp: 0 };
    const up = (type: string, fields: object) => target.dispatchEvent(Object.assign(new Event(type), fields));
    for (const [type, fields] of [
      ["keyup", { code: "KeyD", key: "d" }],
      ["keyup", { code: "MetaLeft", key: "Meta" }],
      ["blur", {}],
    ] as const) {
      let ends = 0;
      followPress(press as KeyboardEvent, () => (ends += 1));
      up("keyup", { code: "KeyX", key: "x" });
      assert.equal(ends, 0);
      up(type, fields);
      up("keyup", { code: "KeyD", key: "d" });
      assert.equal(ends, 1);
    }
  } finally {
    held.window = before;
  }
});
