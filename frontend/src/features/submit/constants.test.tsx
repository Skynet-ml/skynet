import assert from "node:assert/strict";
import { test } from "node:test";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { slideVariants } from "./constants";

void test("forward enters from the side the reader moves to, back from the other", () => {
  for (const [locale, forward] of [
    ["en", 80],
    ["he", -80],
  ] as const) {
    setClientLocale(locale);
    assert.equal(slideVariants.enter(1).x, forward, locale);
    // A visited step may wait on the wrong side, so the entrance starts at its own side.
    assert.deepEqual(slideVariants.center(1).x, [forward, 0], locale);
    assert.deepEqual(slideVariants.center(-1).x, [-forward, 0], locale);
  }
});
