import assert from "node:assert/strict";
import { test } from "node:test";

import { chatComputer, EMPTY_COMPUTER, parseComputerState } from "./computer-state.ts";

test("the desktop state is read and malformed parts are dropped", () => {
  assert.deepEqual(parseComputerState(null), EMPTY_COMPUTER);
  assert.deepEqual(parseComputerState("x"), EMPTY_COMPUTER);
  const state = parseComputerState({
    pending: [
      {
        id: "r1",
        chat: "c1",
        reason: "Make a note",
        apps: [
          {
            name: "Notes",
            bundleId: "com.apple.Notes",
            tier: "full",
            icon: "data:image/png;base64,AA",
          },
          {
            name: "Safari",
            bundleId: "com.apple.Safari",
            tier: "root",
            icon: "https://x.test/i.png",
          },
          { bundleId: "no.name" },
          null,
        ],
      },
      { id: "", chat: "c1", apps: [{ name: "Notes" }] },
      { id: "r2", chat: "c1", apps: [] },
      { id: "r3", apps: [{ name: "Notes" }] },
      null,
    ],
    using: { chat: "c1", name: "Notes" },
  });
  assert.deepEqual(state, {
    pending: [
      {
        id: "r1",
        chat: "c1",
        kind: "apps",
        reason: "Make a note",
        apps: [
          {
            name: "Notes",
            bundleId: "com.apple.Notes",
            tier: "full",
            icon: "data:image/png;base64,AA",
          },
          { name: "Safari", bundleId: "com.apple.Safari", tier: "read" },
        ],
      },
    ],
    using: { chat: "c1", name: "Notes", bundleId: "" },
    access: true,
  });
  assert.equal(parseComputerState({ pending: [], using: { name: "Notes" } }).using, null);
});

test("each chat sees only its own cards and bar", () => {
  const state = parseComputerState({
    pending: [
      { id: "a", chat: "c1", apps: [{ name: "Notes", tier: "full" }] },
      { id: "b", chat: "c2", apps: [{ name: "Maps", tier: "full" }] },
    ],
    using: { chat: "c2", name: "Maps", bundleId: "com.apple.Maps" },
  });
  const first = chatComputer(state, "c1");
  assert.deepEqual(
    first.pending.map((card) => card.id),
    ["a"],
  );
  assert.equal(first.using, null);
  assert.equal(chatComputer(state, "c2").using?.name, "Maps");
  assert.deepEqual(chatComputer(state, ""), { ...EMPTY_COMPUTER, access: true });
});

test("idle access of any chat is known in each chat", () => {
  const state = parseComputerState({ pending: [], using: null, access: true });
  assert.deepEqual(chatComputer(state, "c1"), { pending: [], using: null, access: true });
  assert.equal(chatComputer(state, "").access, true);
  assert.equal(parseComputerState({ pending: [], using: null, access: false }).access, false);
  assert.equal(parseComputerState({ pending: [], using: null, access: "yes" }).access, false);
});

test("full-screen and clipboard cards need no apps, and an unknown kind is dropped", () => {
  const state = parseComputerState({
    pending: [
      { id: "s", chat: "c1", kind: "screen", reason: "Drag a file", apps: [] },
      { id: "k", chat: "c1", kind: "clipboard" },
      { id: "x", chat: "c1", kind: "keychain", apps: [{ name: "Notes" }] },
      { id: "e", chat: "c1", kind: "apps", apps: [] },
    ],
    using: { chat: "c1", name: "", bundleId: "", screen: true },
  });
  assert.deepEqual(state, {
    pending: [
      { id: "s", chat: "c1", kind: "screen", reason: "Drag a file", apps: [] },
      { id: "k", chat: "c1", kind: "clipboard", reason: "", apps: [] },
    ],
    using: { chat: "c1", name: "", bundleId: "", screen: true },
    access: true,
  });
  assert.equal(
    parseComputerState({ pending: [], using: { chat: "c1", name: "Notes", screen: "yes" } }).using
      ?.screen,
    undefined,
  );
});
