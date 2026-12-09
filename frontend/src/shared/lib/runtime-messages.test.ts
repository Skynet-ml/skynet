import { test } from "node:test";
import assert from "node:assert/strict";

(globalThis as { window?: unknown }).window = {};

const { adoptDevMessages, getActiveMessages, mergeClientMessages } = await import(
  "./runtime-messages.ts"
);

// A dev server refresh must not drop the legal strings the popup loaded.
test("a newer dev catalog keeps the merged legal keys", () => {
  adoptDevMessages({ "a.key": "A" });
  mergeClientMessages({ "legal.chrome.sections": "Sections" });
  adoptDevMessages({ "a.key": "A2" });
  assert.deepEqual(getActiveMessages(), { "legal.chrome.sections": "Sections", "a.key": "A2" });
});
