import assert from "node:assert/strict";
import test from "node:test";

import { handleComposerEscape, heldKeyActs, isModLetter } from "./composer-keys.ts";

test("Escape stops a streaming composer through its Stop callback", () => {
  let stops = 0;
  let prevented = false;
  const handled = handleComposerEscape({ key: "Escape", preventDefault: () => { prevented = true; } }, {
    streaming: true, popupOpen: false, composing: false,
  }, () => { stops += 1; });
  assert.equal(handled, true);
  assert.equal(prevented, true);
  assert.equal(stops, 1);
});

for (const state of [
  { streaming: false, popupOpen: false, composing: false },
  { streaming: true, popupOpen: true, composing: false },
  { streaming: true, popupOpen: false, composing: true },
]) {
  test(`Escape does not stop with ${JSON.stringify(state)}`, () => {
    assert.equal(handleComposerEscape({ key: "Escape", preventDefault: () => assert.fail("consumed") }, state,
      () => assert.fail("stopped")), false);
  });
}

test("a consumed Escape or another key does not stop", () => {
  for (const event of [{ key: "Escape", defaultPrevented: true }, { key: "Enter" }]) {
    assert.equal(handleComposerEscape({ ...event, preventDefault: () => assert.fail("consumed") }, {
      streaming: true, popupOpen: false, composing: false,
    }, () => assert.fail("stopped")), false);
  }
});

test("with the user's own stop key, that press stops and Escape does not", () => {
  let stops = 0;
  const press = (key: string, own: boolean) => handleComposerEscape({ key, preventDefault: () => {} }, {
    streaming: true, popupOpen: false, composing: false, stops: own,
  }, () => { stops += 1; });
  assert.equal(press("Escape", false), false);
  assert.equal(press("q", true), true);
  assert.equal(stops, 1);
});

test("a held key acts once: Escape and a menu's Enter or Tab do not repeat, and new lines do", () => {
  const key = (name: string, more = {}) => ({
    key: name, repeat: true, shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, ...more,
  });
  assert.equal(heldKeyActs(key("Escape"), false), true);
  assert.equal(heldKeyActs(key("Escape", { repeat: false }), true), false);
  assert.equal(heldKeyActs(key("Enter"), true), true);
  assert.equal(heldKeyActs(key("Tab"), true), true);
  assert.equal(heldKeyActs(key("Enter", { metaKey: true }), false), true);
  assert.equal(heldKeyActs(key("Enter", { shiftKey: true }), false), false);
  assert.equal(heldKeyActs(key("Backspace"), true), false);
});

test("a letter shortcut works on any keyboard layout, with one of Cmd and Ctrl", () => {
  const key = (more = {}) => ({
    key: "D", code: "KeyD", shiftKey: true, altKey: false, ctrlKey: false, metaKey: true, ...more,
  });
  assert.equal(isModLetter(key(), "d", true), true);
  assert.equal(isModLetter(key({ metaKey: false, ctrlKey: true }), "d", true), true);
  assert.equal(isModLetter(key({ key: "\u05d2" }), "d", true), true);
  // A Dvorak layout has another letter on this key.
  assert.equal(isModLetter(key({ key: "E" }), "d", true), false);
  assert.equal(isModLetter(key({ shiftKey: false }), "d", true), false);
  assert.equal(isModLetter(key({ metaKey: false }), "d", true), false);
});
