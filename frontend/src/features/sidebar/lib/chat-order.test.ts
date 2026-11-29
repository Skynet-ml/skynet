import assert from "node:assert/strict";
import { test } from "node:test";

import { applyChatOrder, reorderChatIds } from "./chat-order.ts";

const rows = (...ids: string[]) => ids.map((id) => ({ id }));
const ids = (list: Array<{ id: string }>) => list.map((row) => row.id);

test("with no stored order the rows keep their order", () => {
  assert.deepEqual(ids(applyChatOrder(rows("a", "b", "c"), [])), ["a", "b", "c"]);
});

test("stored rows follow the stored order and new rows show first", () => {
  assert.deepEqual(ids(applyChatOrder(rows("n1", "a", "n2", "b", "c"), ["c", "a", "b"])), [
    "n1",
    "n2",
    "c",
    "a",
    "b",
  ]);
});

test("a stored id with no row is ignored", () => {
  assert.deepEqual(ids(applyChatOrder(rows("a", "b"), ["b", "gone", "a"])), ["b", "a"]);
});

test("the first move stores every row on view", () => {
  assert.deepEqual(reorderChatIds([], ["a", "b", "c"], ["c", "a", "b"]), ["c", "a", "b"]);
});

test("a move of some rows keeps the place of the other rows", () => {
  // Rows b and d are on view in an Unreads filter; the user swaps them.
  assert.deepEqual(reorderChatIds(["a", "b", "c", "d"], ["b", "d"], ["d", "b"]), [
    "a",
    "d",
    "c",
    "b",
  ]);
});

test("a stored id that is not on view stays in the store", () => {
  assert.deepEqual(reorderChatIds(["a", "unloaded", "b"], ["a", "b"], ["b", "a"]), [
    "b",
    "unloaded",
    "a",
  ]);
});

test("a new row goes first, then moves with the others", () => {
  assert.deepEqual(reorderChatIds(["a", "b"], ["new", "a", "b"], ["a", "new", "b"]), [
    "a",
    "new",
    "b",
  ]);
});
