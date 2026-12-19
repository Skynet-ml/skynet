import test from "node:test";
import assert from "node:assert/strict";

import { HIGHLIGHT_CACHE_SIZE, cacheHighlight, cachedHighlight } from "./highlight-cache.ts";

test("the highlight cache keeps the 100 most recently used results", () => {
  assert.equal(HIGHLIGHT_CACHE_SIZE, 100);
  const tokens = (i: number) => [{ text: String(i) }];
  for (let i = 0; i < HIGHLIGHT_CACHE_SIZE; i++) cacheHighlight("py", `code ${i}`, tokens(i));
  // A read makes the oldest entry the newest, so the next insert drops entry 1 instead.
  assert.deepEqual(cachedHighlight("py", "code 0"), tokens(0));
  cacheHighlight("py", "code new", tokens(-1));
  assert.deepEqual(cachedHighlight("py", "code 0"), tokens(0));
  assert.equal(cachedHighlight("py", "code 1"), null);
  assert.deepEqual(cachedHighlight("py", "code new"), tokens(-1));
  // The language is part of the key.
  assert.equal(cachedHighlight("js", "code 2"), null);
});
