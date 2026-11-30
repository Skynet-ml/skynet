import assert from "node:assert/strict";
import { test } from "node:test";

import {
  parseCollapsedGroups,
  readCollapsedGroups,
  toggleCollapsedGroup,
} from "./collapsed-groups.ts";

function fakeStorage(): Map<string, string> {
  const store = new Map<string, string>();
  (globalThis as { window?: unknown }).window = {
    localStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
    },
  };
  return store;
}

test("stored group keys parse back to a set", () => {
  assert.deepEqual([...parseCollapsedGroups('["repo:a","none"]')], ["repo:a", "none"]);
});

test("a missing or bad stored value gives no closed groups", () => {
  assert.equal(parseCollapsedGroups(null).size, 0);
  assert.equal(parseCollapsedGroups("not json").size, 0);
  assert.equal(parseCollapsedGroups('{"a":1}').size, 0);
  assert.deepEqual([...parseCollapsedGroups('["a",3,null]')], ["a"]);
});

test("a toggle closes an open group, opens a closed one, and stores the result", () => {
  const store = fakeStorage();
  const closed = toggleCollapsedGroup("k", new Set(), "a");
  assert.deepEqual([...closed], ["a"]);
  assert.deepEqual([...readCollapsedGroups("k")], ["a"]);
  const open = toggleCollapsedGroup("k", closed, "a");
  assert.equal(open.size, 0);
  assert.equal(store.get("k"), "[]");
});

test("each list keeps its own closed groups", () => {
  fakeStorage();
  toggleCollapsedGroup("runs", new Set(), "a");
  assert.equal(readCollapsedGroups("chats").size, 0);
});

test("blocked storage still toggles for this visit", () => {
  (globalThis as { window?: unknown }).window = {
    localStorage: {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    },
  };
  assert.equal(readCollapsedGroups("k").size, 0);
  assert.deepEqual([...toggleCollapsedGroup("k", new Set(), "a")], ["a"]);
});
