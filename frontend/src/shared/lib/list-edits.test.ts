import assert from "node:assert/strict";
import { test } from "node:test";

import { createListEdits } from "./list-edits.ts";

type Row = { id: string; name: string; pinned: boolean };
const idOf = (row: Row) => row.id;
const rows = (): Row[] => [
  { id: "a", name: "A", pinned: false },
  { id: "b", name: "B", pinned: false },
];
const settle = () => new Promise((resolve) => setImmediate(resolve));

/** A server that answers when the test says so. */
function server() {
  const calls: Array<{ ok: (value?: object) => void; fail: () => void }> = [];
  const send = () =>
    new Promise<object | void>((resolve, reject) =>
      calls.push({ ok: (value) => resolve(value), fail: () => reject(new Error("refused")) }),
    );
  return { calls, send };
}

void test("a change shows before the answer, and a failure takes back only that change", async () => {
  const edits = createListEdits<{ name: string; pinned: boolean }>();
  const { calls, send } = server();
  const base = rows();
  const shown = () => edits.show(base, edits.savedNow(), idOf);
  assert.equal(shown(), base, "no change keeps the same list");
  const rename = edits.change(["a"], { name: "New" }, send);
  const pin = edits.change(["b"], { pinned: true }, send);
  assert.deepEqual(shown().map((row) => [row.name, row.pinned]), [["New", false], ["B", true]]);
  await settle();
  calls[0]!.fail();
  await assert.rejects(rename, /refused/);
  assert.deepEqual(shown().map((row) => [row.name, row.pinned]), [["A", false], ["B", true]]);
  calls[1]!.ok();
  await pin;
});

void test("two changes of one row reach the server in order, and the last one stays", async () => {
  const edits = createListEdits<{ name: string; pinned: boolean }>();
  const { calls, send } = server();
  const name = () => edits.show(rows(), new Set(), idOf)[0]!.name;
  const first = edits.change(["a"], { name: "One" }, send);
  const second = edits.change(["a"], { name: "Two" }, send);
  await settle();
  assert.equal(calls.length, 1, "the second save waits for the first");
  assert.equal(name(), "Two");
  calls[0]!.fail();
  await assert.rejects(first);
  assert.equal(name(), "Two", "the failure of the first does not touch the second");
  await settle();
  calls[1]!.ok();
  await second;
  assert.equal(name(), "Two");

  const third = edits.change(["a"], { name: "Three" }, send);
  await settle();
  calls[2]!.fail();
  await assert.rejects(third);
  assert.equal(name(), "Two", "back to the last saved name, not to the first one");
});

void test("a list read from before the save that answers late does not take the change back", async () => {
  const edits = createListEdits<{ name: string; pinned: boolean }>();
  const { calls, send } = server();
  const early = edits.savedNow();
  const change = edits.change(["a"], { name: "New" }, send);
  const during = edits.savedNow();
  await settle();
  calls[0]!.ok();
  await change;
  const late = edits.savedNow();
  // The newer read lands first, then the two old ones: each keeps its own mark.
  assert.equal(edits.show([{ ...rows()[0]!, name: "Other tab" }], late, idOf)[0]!.name, "Other tab");
  assert.equal(edits.show(rows(), during, idOf)[0]!.name, "New");
  assert.equal(edits.show(rows(), early, idOf)[0]!.name, "New");
});

void test("skipped rows go back, and the server's own values replace the asked ones", async () => {
  const edits = createListEdits<{ name: string; pinned: boolean }>();
  const { calls, send } = server();
  const shown = () => edits.show(rows(), new Set(), idOf);
  const pin = edits.change(["a", "b"], { pinned: true }, send);
  await settle();
  calls[0]!.ok({ skipped: ["b"] });
  await pin;
  assert.deepEqual(shown().map((row) => row.pinned), [true, false]);
  const rename = edits.change(["b"], { name: " New " }, send);
  await settle();
  calls[1]!.ok({ patch: { name: "New" } });
  await rename;
  assert.equal(shown()[1]!.name, "New");
});

void test("a row with no id never changes", async () => {
  const edits = createListEdits<{ name: string }>();
  await edits.change(["a"], { name: "New" }, async () => undefined);
  assert.equal(edits.show(rows(), new Set(), () => null)[0]!.name, "A");
});
