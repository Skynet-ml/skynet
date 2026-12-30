import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { keyboardInset } from "./use-keyboard-inset.ts";

const base = { fullHeight: 844, layoutHeight: 844, visibleHeight: 844, scale: 1, typing: true };

test("no keyboard gives null", () => {
  assert.equal(keyboardInset(base), null);
});

test("iOS keeps the page height, so the inset is the covered part", () => {
  assert.equal(keyboardInset({ ...base, visibleHeight: 508 }), 336);
});

test("Android makes the page shorter, so nothing is covered but the keyboard is open", () => {
  assert.equal(keyboardInset({ ...base, layoutHeight: 508, visibleHeight: 508 }), 0);
});

test("a browser toolbar, a pinch zoom and a page with no field in use are not a keyboard", () => {
  assert.equal(keyboardInset({ ...base, visibleHeight: 760 }), null);
  assert.equal(keyboardInset({ ...base, visibleHeight: 400, scale: 2 }), null);
  assert.equal(keyboardInset({ ...base, visibleHeight: 508, typing: false }), null);
});

test("fields on a phone have 16px text, so iOS does not zoom the page", () => {
  const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");
  const rule = css.match(
    /@media \(max-width: 767px\) \{\s*input:not[^{]*\{\s*font-size: 16px !important;/,
  )?.[0];
  assert.ok(rule);
  for (const field of ["textarea", "select", ".composer-scroll", '[contenteditable="true"]'])
    assert.ok(rule.includes(field), field);
});
