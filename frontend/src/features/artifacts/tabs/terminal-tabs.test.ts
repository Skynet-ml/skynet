import { test } from "node:test";
import assert from "node:assert/strict";
import { MAX_TAB, tabQuery, terminalId, terminalsFull } from "./terminal-tabs.ts";

test("tabQuery adds the tab only for extra tabs", () => {
  assert.equal(tabQuery(0), "");
  assert.equal(tabQuery(0, { since: 5 }), "?since=5");
  assert.equal(tabQuery(2, { since: 5 }), "?since=5&tab=2");
});

test("terminalsFull stops one more tab when each shell number has a tab", () => {
  const tabs = Array.from({ length: MAX_TAB }, () => ({ kind: "terminal" }));
  assert.equal(terminalsFull([...tabs, { kind: "data" }]), false);
  assert.equal(terminalsFull([...tabs, { kind: "terminal" }]), true);
});

test("terminalId names the pane tab of a shell", () => {
  assert.deepEqual([0, 1, 99].map(terminalId), ["terminal", "terminal#2", "terminal#100"]);
});
