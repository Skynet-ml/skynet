import assert from "node:assert/strict";
import { test } from "node:test";

import { DARK_THEMES, LIGHT_THEMES, diffColors } from "./code-appearance.ts";

void test("an unknown theme id gets the default diff pair", () => {
  assert.deepEqual(diffColors("light", "nope"), ["#00a240", "#ba2623"]);
  assert.deepEqual(diffColors("dark", "nope"), ["#40c977", "#fa423e"]);
});

void test("an id that names an Object.prototype member gets the default diff pair", () => {
  assert.deepEqual(diffColors("light", "constructor"), diffColors("light", "skynet"));
  assert.deepEqual(diffColors("dark", "toString"), diffColors("dark", "skynet"));
  assert.deepEqual(diffColors("dark", "__proto__"), diffColors("dark", "skynet"));
});

void test("every code theme has its own diff pair", () => {
  for (const [mode, themes] of [
    ["light", LIGHT_THEMES],
    ["dark", DARK_THEMES],
  ] as const) {
    const fallback = diffColors(mode, "skynet");
    for (const { id } of themes) {
      if (id === "skynet") continue;
      assert.notDeepEqual(diffColors(mode, id), fallback, `${mode} theme ${id} has no diff pair`);
    }
  }
});
