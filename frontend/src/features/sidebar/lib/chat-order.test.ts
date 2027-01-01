import assert from "node:assert/strict";
import { test } from "node:test";

import { applyChatOrder, reorderChatIds, withEngineOrder, withMove } from "./chat-order.ts";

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

test("the engine's chats take the places they hold in the engine's order; other chats stay", () => {
  const places = [
    { id: "a", pinned: false, orderKey: "3" },
    { id: "b", pinned: false, orderKey: "1" },
    { id: "new", pinned: false, orderKey: "0" },
    { id: "p", pinned: true, orderKey: "9" },
    { id: "q", pinned: true, orderKey: "~2" },
    { id: "done", pinned: false, orderKey: null },
    { id: "old", pinned: false },
  ];
  assert.deepEqual(withEngineOrder(["a", "web", "q", "b", "done", "p", "old"], places), [
    "new",
    "b",
    "web",
    "p",
    "a",
    "done",
    "q",
    "old",
  ]);
  assert.deepEqual(withEngineOrder(["a", "web"], []), ["a", "web"]);
});

test("the moves of two windows both stay, in both orders", () => {
  // Both start from a, b, c, d, e.
  const one = ["e", "a", "b", "c", "d"];
  const two = ["a", "c", "d", "b", "e"];
  assert.deepEqual(withMove(two, { ids: one, moved: ["e"] }), ["e", "a", "c", "d", "b"]);
  assert.deepEqual(withMove(one, { ids: two, moved: ["b"] }), ["e", "a", "c", "d", "b"]);
});

test("a move goes into an empty order: a blocked storage reads as an empty list", () => {
  assert.deepEqual(withMove([], { ids: ["b", "a"], moved: ["b"] }), ["b", "a"]);
});

test("a move goes into an order that has newer moves of other chats", () => {
  const move = { ids: ["new", "a", "c", "b"], moved: ["c"] };
  // "b" went first in the meantime, and keeps that place. "c" goes after "a".
  assert.deepEqual(withMove(["b", "a", "c"], move), ["new", "b", "a", "c"]);
  // A new chat that already has a place keeps it.
  assert.deepEqual(withMove(["a", "b", "new", "c"], move), ["a", "c", "b", "new"]);
  assert.deepEqual(withMove(["a", "b"], { ids: ["b", "a"], moved: ["b"] }), ["b", "a"]);
});
