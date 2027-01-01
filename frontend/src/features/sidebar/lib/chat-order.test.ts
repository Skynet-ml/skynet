import assert from "node:assert/strict";
import { test } from "node:test";

import { applyChatOrder, moveId, withEngineOrder, withMove } from "./chat-order.ts";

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
  assert.deepEqual(moveId([], ["a", "b", "c"], ["c", "a", "b"], "c"), ["c", "a", "b"]);
});

test("a move goes next to its neighbour on view, and no other chat changes its place", () => {
  // Rows b and d are on view; the others are hidden or in another group.
  const stored = ["a", "b", "c", "d", "e"];
  assert.deepEqual(moveId(stored, ["b", "d"], ["d", "b"], "b"), ["a", "c", "d", "b", "e"]);
  assert.deepEqual(moveId(stored, ["b", "d"], ["d", "b"], "d"), ["a", "d", "b", "c", "e"]);
});

test("a new row goes first, then moves with the others", () => {
  assert.deepEqual(moveId(["a", "b"], ["new", "a", "b"], ["a", "new", "b"], "new"), ["a", "new", "b"]);
});

test("the engine orders its chats; each other chat is under the chat above it", () => {
  const places = [
    { id: "a", pinned: false, orderKey: "3" },
    { id: "b", pinned: false, orderKey: "1" },
    { id: "new", pinned: false, orderKey: "0" },
    { id: "p", pinned: true, orderKey: "9" },
    { id: "q", pinned: true, orderKey: "~2" },
    { id: "done", pinned: false, orderKey: null },
    { id: "old", pinned: false },
  ];
  const stored = ["top", "a", "web", "q", "b", "done", "p", "old"];
  assert.deepEqual(withEngineOrder(stored, places, []), [
    "top",
    "p",
    "old",
    "q",
    "new",
    "b",
    "done",
    "a",
    "web",
  ]);
  assert.deepEqual(withEngineOrder(["a", "web"], [], []), ["a", "web"]);
});

test("an open move shows the same before and after the engine's order has it", () => {
  const places = (...order: string[]) =>
    order.map((id, index) => ({ id, pinned: false, orderKey: String(index) }));
  const move = { ids: ["c", "b", "web", "a"], moved: ["a"] };
  for (const engine of [places("a", "c", "b"), places("c", "b", "a")])
    assert.deepEqual(withEngineOrder(["a", "c", "b", "web"], engine, [move]), move.ids);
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
