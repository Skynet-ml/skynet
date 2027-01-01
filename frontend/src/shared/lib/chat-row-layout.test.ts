import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DEFAULT_CHAT_ROW_LAYOUT,
  moveChatRowItem,
  parseChatRowLayout,
  storeChatRowLayout,
} from "./chat-row-layout.ts";

void test("no stored layout is today's row, and today's row stores nothing", () => {
  assert.deepEqual(parseChatRowLayout(""), DEFAULT_CHAT_ROW_LAYOUT);
  assert.equal(storeChatRowLayout(DEFAULT_CHAT_ROW_LAYOUT), "");
});

void test("a stored layout keeps its order and drops what it does not know", () => {
  const layout = parseChatRowLayout("time:below,project:hidden,color:beside,time:beside,pin:left");
  assert.deepEqual(
    layout.map(({ id, at }) => `${id}:${at}`),
    [
      "time:below",
      "project:hidden",
      "branch:hidden",
      "place:hidden",
      "terminals:hidden",
      "subagents:hidden",
      "issues:hidden",
      "agent:hidden",
      "pull:beside",
      "pin:beside",
    ],
  );
  assert.deepEqual(parseChatRowLayout(storeChatRowLayout(layout)), layout);
});

void test("an item moves by one place and stops at the ends", () => {
  const moved = moveChatRowItem(DEFAULT_CHAT_ROW_LAYOUT, "branch", -1);
  assert.deepEqual(moved.slice(0, 2).map(({ id }) => id), ["branch", "project"]);
  assert.equal(moveChatRowItem(DEFAULT_CHAT_ROW_LAYOUT, "project", -1), DEFAULT_CHAT_ROW_LAYOUT);
  assert.equal(moveChatRowItem(DEFAULT_CHAT_ROW_LAYOUT, "pin", 1), DEFAULT_CHAT_ROW_LAYOUT);
});
