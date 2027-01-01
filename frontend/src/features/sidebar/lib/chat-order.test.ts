import assert from "node:assert/strict";
import { test } from "node:test";

import { applyChatOrder, movedIds, reorderChatIds, withEngineOrder, withMove, withTheirMoves } from "./chat-order.ts";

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

test("a move is the fewest ids that explain the new order", () => {
  assert.deepEqual(movedIds(["a", "b", "c", "d"], ["d", "a", "b", "c"]), ["d"]);
  assert.deepEqual(movedIds(["a", "b", "c", "d"], ["b", "c", "d", "a"]), ["a"]);
  assert.deepEqual(movedIds(["a", "b"], ["new", "a", "b"]), ["new"]);
  assert.deepEqual(movedIds(["a", "b"], ["a", "b"]), []);
});

test("the moves of two windows both stay, in both orders", () => {
  const before = ["a", "b", "c", "d", "e"];
  const one = ["e", "a", "b", "c", "d"];
  const two = ["a", "c", "d", "b", "e"];
  assert.deepEqual(withTheirMoves(two, before, one), ["e", "a", "c", "d", "b"]);
  assert.deepEqual(withTheirMoves(one, before, two), ["e", "a", "c", "d", "b"]);
});

test("without a move of another window the order stays as it is", () => {
  assert.deepEqual(withTheirMoves(["b", "new", "a"], ["a", "b"], ["a", "b"]), ["b", "new", "a"]);
  // A blocked storage reads as an empty list.
  assert.deepEqual(withTheirMoves(["b", "a"], ["a", "b"], []), ["b", "a"]);
  assert.deepEqual(withTheirMoves(["b", "new", "a"], ["a", "b"], ["new", "a", "b"]), ["b", "new", "a"]);
});

test("a move goes into an order that has newer moves of other chats", () => {
  const move = { ids: ["new", "a", "c", "b"], moved: ["c"] };
  // "b" went first in the meantime, and keeps that place. "c" goes after "a".
  assert.deepEqual(withMove(["b", "a", "c"], move), ["new", "b", "a", "c"]);
  // A new chat that already has a place keeps it.
  assert.deepEqual(withMove(["a", "b", "new", "c"], move), ["a", "c", "b", "new"]);
  assert.deepEqual(withMove(["a", "b"], { ids: ["b", "a"], moved: ["b"] }), ["b", "a"]);
});
