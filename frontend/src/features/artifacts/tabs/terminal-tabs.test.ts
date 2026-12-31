import { test } from "node:test";
import assert from "node:assert/strict";
import { freeShell, MAX_TAB, needsOwnShell, tabQuery, terminalId, terminalsFull } from "./terminal-tabs.ts";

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

test("a new Terminal tab after the agent's tab closed gets a shell of its own", () => {
  const tab = (id: string) => ({ id, kind: "terminal" });
  assert.equal(needsOwnShell([], false), false);
  assert.equal(needsOwnShell([tab("terminal")], false), true);
  assert.equal(needsOwnShell([], true), true);
  assert.equal(needsOwnShell([tab("terminal#2")], true), true);
  // Only the agent's number is free, so the new tab takes it.
  const full = Array.from({ length: MAX_TAB }, (_, i) => tab(`terminal#${i + 2}`));
  assert.equal(needsOwnShell(full, true), false);
});

test("the shells of a split tab count, and a split takes the last free number", () => {
  const split = { id: "terminal", kind: "terminal", ref: "h:99,98" };
  const rest = Array.from({ length: MAX_TAB - 3 }, (_, i) => ({ id: `t${i}`, kind: "terminal" }));
  assert.equal(terminalsFull([split, ...rest]), false);
  assert.equal(terminalsFull([split, ...rest, { kind: "terminal" }]), true);
  assert.equal(freeShell([0, 99, 98]), 97);
  assert.equal(freeShell(Array.from({ length: MAX_TAB + 1 }, (_, n) => n)), null);
});
