import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyGroupOrder,
  bucketChats,
  CHAT_ENVIRONMENT_ORDER,
  CHAT_STATUS_ORDER,
  chatStatus,
  DEFAULT_CHAT_VIEW,
  inActivityWindow,
  isDefaultChatView,
  moveGroupKey,
} from "./chat-groups.ts";
import { reorderChatIds } from "./chat-order.ts";

const activity = { waiting: new Set(["w", "wb"]), busy: new Set(["b", "wb", "bu"]) };
const unread = new Set(["u", "bu"]);

test("chatStatus puts waiting first, then working, then unread", () => {
  assert.equal(chatStatus("w", activity, unread), "waiting");
  assert.equal(chatStatus("wb", activity, unread), "waiting");
  assert.equal(chatStatus("b", activity, unread), "working");
  assert.equal(chatStatus("bu", activity, unread), "working");
  assert.equal(chatStatus("u", activity, unread), "unread");
  assert.equal(chatStatus("x", activity, unread), "done");
});

test("bucketChats keeps the bucket order and the row order, and drops empty buckets", () => {
  const rows = ["x", "u", "w", "y", "b"];
  const groups = bucketChats(rows, CHAT_STATUS_ORDER, (id) => chatStatus(id, activity, unread));
  assert.deepEqual(groups, [
    { key: "waiting", items: ["w"] },
    { key: "unread", items: ["u"] },
    { key: "working", items: ["b"] },
    { key: "done", items: ["x", "y"] },
  ]);
});

test("bucketChats groups by environment with this computer first", () => {
  const rows = [
    { id: "a", cloud: true },
    { id: "b", cloud: false },
  ];
  const groups = bucketChats(rows, CHAT_ENVIRONMENT_ORDER, (row) => (row.cloud ? "cloud" : "local"));
  assert.deepEqual(
    groups.map((g) => [g.key, g.items.map((r) => r.id)]),
    [
      ["local", ["b"]],
      ["cloud", ["a"]],
    ],
  );
});

test("isDefaultChatView is false while any group keeps its own filter", () => {
  assert.equal(isDefaultChatView(DEFAULT_CHAT_VIEW, new Set()), true);
  assert.equal(isDefaultChatView(DEFAULT_CHAT_VIEW, new Set(["status:done"])), false);
  assert.equal(isDefaultChatView({ ...DEFAULT_CHAT_VIEW, sort: "name" }, new Set()), false);
});

test("isDefaultChatView is false for a changed direction or activity window", () => {
  assert.equal(isDefaultChatView({ ...DEFAULT_CHAT_VIEW, direction: "asc" }, new Set()), false);
  assert.equal(isDefaultChatView({ ...DEFAULT_CHAT_VIEW, activity: "7" }, new Set()), false);
});

test("inActivityWindow keeps a chat only inside the chosen number of days", () => {
  const day = 24 * 60 * 60 * 1000;
  const now = 100 * day;
  assert.equal(inActivityWindow(0, "all", now), true);
  assert.equal(inActivityWindow(now - day, "1", now), true);
  assert.equal(inActivityWindow(now - day - 1, "1", now), false);
  assert.equal(inActivityWindow(now - 29 * day, "30", now), true);
  assert.equal(inActivityWindow(now - 31 * day, "30", now), false);
});

test("applyGroupOrder puts new groups first, then the stored order", () => {
  const groups = [{ key: "a" }, { key: "b" }, { key: "c" }, { key: "d" }];
  assert.deepEqual(
    applyGroupOrder(groups, ["c", "x", "a"]).map((g) => g.key),
    ["b", "d", "c", "a"],
  );
  assert.deepEqual(applyGroupOrder(groups, []).map((g) => g.key), ["a", "b", "c", "d"]);
});

test("moveGroupKey swaps a group with its neighbor and stops at the ends", () => {
  assert.deepEqual(moveGroupKey(["a", "b", "c"], "b", -1), ["b", "a", "c"]);
  assert.deepEqual(moveGroupKey(["a", "b", "c"], "b", 1), ["a", "c", "b"]);
  assert.deepEqual(moveGroupKey(["a", "b", "c"], "a", -1), ["a", "b", "c"]);
  assert.deepEqual(moveGroupKey(["a", "b", "c"], "c", 1), ["a", "b", "c"]);
});

test("a group that moves while another group is hidden leaves the hidden group in its place", () => {
  const stored = ["waiting", "unread", "done", "working"];
  const shown = ["unread", "done", "working"];
  const next = reorderChatIds(stored, shown, moveGroupKey(shown, "working", -1));
  assert.deepEqual(next, ["waiting", "unread", "working", "done"]);
});
