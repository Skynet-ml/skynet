import assert from "node:assert/strict";
import { test } from "node:test";

import { nextStop, type TreeStop } from "./tree-keys.ts";

//        a
//   b    r    c
//             d
const STOPS: TreeStop[] = [
  { key: "a", parent: null, x: 2, y: 0 },
  { key: "b", parent: "a", x: 1, y: 1 },
  { key: "c", parent: "a", x: 3.5, y: 1 },
  { key: "d", parent: "c", x: 3.5, y: 2 },
  { key: "r", parent: "a", x: 2, y: 1 },
];

test("arrows follow the drawing", () => {
  assert.equal(nextStop(STOPS, "a", "ArrowDown"), "r");
  assert.equal(nextStop(STOPS, "r", "ArrowUp"), "a");
  assert.equal(nextStop(STOPS, "b", "ArrowRight"), "r");
  assert.equal(nextStop(STOPS, "c", "ArrowLeft"), "r");
  assert.equal(nextStop(STOPS, "a", "End"), "d");
  assert.equal(nextStop(STOPS, "d", "Home"), "a");
});

test("a key with nothing in its direction stays where it is", () => {
  assert.equal(nextStop(STOPS, "a", "ArrowUp"), null);
  assert.equal(nextStop(STOPS, "d", "ArrowDown"), null);
  assert.equal(nextStop(STOPS, "b", "ArrowLeft"), null);
  assert.equal(nextStop(STOPS, "a", "x"), null);
  assert.equal(nextStop(STOPS, "gone", "ArrowUp"), null);
});
