import assert from "node:assert/strict";
import test from "node:test";
import { findPrivateText } from "./private-text.ts";

const found = (text: string) => findPrivateText(text).map(([start, end]) => text.slice(start, end));

test("finds emails, addresses, keys and amounts", () => {
  const key = `sk-${"a".repeat(12)}`;
  assert.deepEqual(found(`demo@example.org at 192.0.2.1 with ${key} for $12.50`), [
    "demo@example.org",
    "192.0.2.1",
    key,
    "$12.50",
  ]);
  assert.deepEqual(found("costs ₪40"), ["₪40"]);
  assert.deepEqual(found("2001:db8:0:1::5"), ["2001:db8:0:1::5"]);
});

test("leaves ordinary text alone", () => {
  assert.deepEqual(found("Version 2.4.1 at 12:30 changed 14 files in src/app.ts"), []);
});
