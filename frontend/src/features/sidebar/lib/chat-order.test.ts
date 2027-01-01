import assert from "node:assert/strict";
import { test } from "node:test";

import { applyChatOrder, moveId, ownPlaces, withEngineOrder, withMove, withoutPlaces, withTopFirst, type ChatPlace } from "./chat-order.ts";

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

test("the engine orders its chats; each other chat is under the chat of its part above it", () => {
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
  assert.deepEqual(withEngineOrder(stored, places, {}, []), [
    "p",
    "q",
    "top",
    "new",
    "b",
    "done",
    "old",
    "a",
    "web",
  ]);
  assert.deepEqual(withEngineOrder(["a", "web"], [], {}, []), ["a", "web"]);
});

test("an open move shows the same before and after the engine's order has it", () => {
  const places = (...order: string[]) =>
    order.map((id, index) => ({ id, pinned: false, orderKey: String(index) }));
  const move = { ids: ["c", "b", "web", "a"], moved: ["a"] };
  for (const engine of [places("a", "c", "b"), places("c", "b", "a")])
    assert.deepEqual(withEngineOrder(["a", "c", "b", "web"], engine, {}, [move]), move.ids);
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

const chat = (id: string, orderKey?: string | null, pinned = false): ChatPlace => ({ id, orderKey, pinned });

test("a change of one engine chat does not move the other chats among each other", () => {
  const order = ["a", "b", "web", "c"];
  const own = ownPlaces(order, [chat("a", "1"), chat("b", "2"), chat("c", "3")], {});
  const shown = (...chats: ChatPlace[]) => withEngineOrder(order, chats, own, []);
  const [a, c] = [chat("a", "1"), chat("c", "3")];
  // Pinned, unpinned at its old place, done (no key), active again on top, deleted.
  assert.deepEqual(shown(a, chat("b", "0", true), c), ["b", "a", "web", "c"]);
  assert.deepEqual(shown(a, chat("b", "2"), c), order);
  assert.deepEqual(shown(a, chat("b", null), c).filter((id) => id !== "b"), ["a", "web", "c"]);
  assert.deepEqual(shown(a, chat("b", "0"), c), ["b", "a", "web", "c"]);
  assert.deepEqual(withEngineOrder(["a", "web", "c"], [a, c], own, []), ["a", "web", "c"]);
});

test("the unpin of a chat above a web chat does not move the web chat", () => {
  const order = ["p1", "p2", "web", "a", "b"];
  const [p1, a, b] = [chat("p1", "1", true), chat("a", "3"), chat("b", "4")];
  const own = ownPlaces(order, [p1, chat("p2", "2", true), a, b], {});
  assert.deepEqual(withEngineOrder(order, [p1, chat("p2", "9"), a, b], own, []), ["p1", "web", "a", "b", "p2"]);
});

test("an old stored order has no places: a web chat goes under the chat of its part that is above it", () => {
  const chats = [chat("a", "1"), chat("p", "1", true), chat("b", "2")];
  assert.deepEqual(withEngineOrder(["a", "p", "web", "b"], chats, {}, []), ["p", "a", "web", "b"]);
});

test("a pinned web chat keeps its place between the pinned chats, and its old place for an unpin", () => {
  const order = ["p", "web", "q", "a", "b"];
  const engine = [chat("p", "1", true), chat("q", "2", true), chat("a", "1"), chat("b", "2")];
  const own = ownPlaces(order, [...engine, chat("web", undefined, true)], {});
  const moved = engine.map((each) => (each.id === "p" ? chat("p", "3") : each));
  assert.deepEqual(withEngineOrder(order, [...moved, chat("web", undefined, true)], own, []), ["web", "q", "a", "b", "p"]);
  const unpinned = ownPlaces(order, [...engine, chat("web")], own);
  assert.deepEqual(withEngineOrder(order, [...engine, chat("web")], unpinned, []), ["p", "q", "web", "a", "b"]);
  assert.deepEqual(withEngineOrder(order, [...engine, chat("web", undefined, true)], unpinned, []), order);
});

test("chats with the same key are in the order of their ids, as in T3, and a web chat stays between them", () => {
  const order = ["a", "b", "web", "d"];
  const chats = [chat("a", "1"), chat("b", "n"), chat("d", "n")];
  const own = ownPlaces(order, chats, {});
  assert.deepEqual(own, { web: { key: "n", id: "b" } });
  for (const list of [chats, [...chats].reverse()]) {
    assert.deepEqual(withEngineOrder(order, list, own, []), order);
    assert.deepEqual(ownPlaces(order, list, own), own);
  }
});

test("a place that is not between the neighbours on view is old only when the user sees the order", () => {
  const order = ["a", "web", "b"];
  const chats = [chat("a", "1"), chat("b", "2")];
  const own = { web: { key: "2", id: "b" } };
  assert.deepEqual(ownPlaces(order, chats, own), own);
  assert.deepEqual(ownPlaces(order, chats, own, { seen: true }), { web: { key: "1", id: "a" } });
});

test("a deleted chat loses its places in both parts", () => {
  const [gone, stays] = [{ key: "1", id: "a" }, { key: "2", id: "b" }];
  const own = { web: gone, "pinned:web": gone, other: stays, "pinned:other": stays };
  assert.deepEqual(withoutPlaces(own, (id) => id === "web"), { other: stays, "pinned:other": stays });
});

test("only a chat with no key that has the top place, or with a place for the other part alone, goes first", () => {
  const old = { key: "1", id: "a" };
  const top = { key: "", id: "" };
  const own = { a: top, old, "pinned:old": top, top, "pinned:fresh": old, unknown: top };
  const chats = [chat("a", "1"), ...["new", "old", "top", "fresh"].map((id) => chat(id))];
  const all = new Set(chats.map(({ id }) => id));
  assert.deepEqual(withTopFirst(["a", "new", "old", "unknown", "top", "fresh"], chats, own, all), [
    "top",
    "fresh",
    "a",
    "new",
    "old",
    "unknown",
  ]);
  const done = ["top", "fresh", "a"];
  assert.equal(withTopFirst(done, chats, own, all), done, "the same list");
  const then = new Set(["fresh"]);
  assert.deepEqual(withTopFirst(["top", "a", "fresh"], chats, own, then), ["top", "fresh", "a"], "below the top chat");
  assert.deepEqual(withTopFirst(["a", "top", "fresh"], chats, own, then), ["fresh", "a", "top"], "only the changed chat");
});
