import assert from "node:assert/strict";
import { test } from "node:test";

import {
  bucketChats,
  CHAT_ENVIRONMENT_ORDER,
  CHAT_STATUS_ORDER,
  chatStatus,
  DEFAULT_CHAT_VIEW,
  isDefaultChatView,
} from "./chat-groups.ts";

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
