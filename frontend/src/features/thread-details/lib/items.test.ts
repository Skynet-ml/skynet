import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension.
import { DEFAULT_ITEMS, formatItems, moveItem, parseItems, showItem } from "./items.ts";

test("the default list stores nothing", () => {
  assert.equal(formatItems(parseItems("")), "");
  assert.equal(formatItems(showItem(showItem(DEFAULT_ITEMS, "usage", true), "usage", false)), "");
});

test("a changed list comes back with its order and hidden items", () => {
  const items = showItem(moveItem(DEFAULT_ITEMS, "openIn", -1), "branch", false);
  const read = parseItems(formatItems(items));
  assert.deepEqual(read, items);
  assert.equal(read[0].id, "openIn");
  assert.equal(read.find(({ id }) => id === "branch")?.shown, false);
});

test("unknown and double names go, and an item that the list does not name takes its default place", () => {
  const read = parseItems("branch,nothing,-workspace,branch");
  assert.equal(read.length, DEFAULT_ITEMS.length);
  assert.equal(new Set(read.map(({ id }) => id)).size, DEFAULT_ITEMS.length);
  assert.deepEqual(read.slice(0, 2).map(({ id }) => id), ["branch", "gitActions"]);
  assert.equal(read.find(({ id }) => id === "gitActions")?.shown, false);
  assert.equal(read.find(({ id }) => id === "workspace")?.shown, false);
});

test("an item at the end of the list does not move out of it", () => {
  assert.equal(moveItem(DEFAULT_ITEMS, "workspace", -1), DEFAULT_ITEMS);
  assert.equal(moveItem(DEFAULT_ITEMS, "machine", 1), DEFAULT_ITEMS);
});
