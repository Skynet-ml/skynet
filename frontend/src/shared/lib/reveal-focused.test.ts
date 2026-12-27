import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

import { revealFocused } from "./reveal-focused.ts";

/** Send the focus to #row and return how often it was scrolled into view. */
function reveals(html: string, focusVisible = true): number {
  const row = new JSDOM(html).window.document.getElementById("row")!;
  let calls = 0;
  row.matches = () => focusVisible;
  row.scrollIntoView = () => void calls++;
  revealFocused({ target: row });
  return calls;
}

void test("a row with the keyboard focus moves clear of the fade of its list", () => {
  assert.equal(reveals('<div class="max-md:edge-fade-x"><b><button id="row"></button></b></div>'), 1);
});

void test("a click, a row of another list, and the list itself do not scroll", () => {
  assert.equal(reveals('<div class="edge-fade-y"><button id="row"></button></div>', false), 0);
  assert.equal(reveals('<div><button id="row"></button></div>'), 0);
  assert.equal(reveals('<div><div id="row" class="edge-fade-y" tabindex="0"></div></div>'), 0);
});
