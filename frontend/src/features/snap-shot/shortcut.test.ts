import assert from "node:assert/strict";
import { test } from "node:test";
import { configKeys, DEFAULT_SHORTCUT, keyCaps, shortcutFrom } from "./shortcut.ts";

const press = (code: string, mods: Partial<Record<"meta" | "ctrl" | "alt" | "shift", true>> = {}) =>
  shortcutFrom(
    {
      code,
      metaKey: Boolean(mods.meta),
      ctrlKey: Boolean(mods.ctrl),
      altKey: Boolean(mods.alt),
      shiftKey: Boolean(mods.shift),
    },
    new Set([code]),
  );

test("a key with a modifier makes a shortcut", () => {
  assert.equal(press("KeyS", { alt: true, shift: true }), "Alt+Shift+KeyS");
});

test("plain keys, Shift with a key, and a modifier alone make none", () => {
  assert.equal(press("KeyS"), null);
  assert.equal(press("KeyS", { shift: true }), null);
  assert.equal(press("AltLeft", { alt: true }), null);
});

test("the two Shift keys together make the default", () => {
  const keys = {
    code: "ShiftRight",
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: true,
  };
  assert.equal(shortcutFrom(keys, new Set(["ShiftLeft", "ShiftRight"])), DEFAULT_SHORTCUT);
});

test("key caps follow the system", () => {
  assert.deepEqual(keyCaps("Alt+Shift+KeyS", true), ["⌥", "⇧", "S"]);
  assert.deepEqual(keyCaps("Control+Digit4", false), ["Ctrl", "4"]);
  assert.deepEqual(keyCaps(DEFAULT_SHORTCUT, true), ["⇧", "⇧"]);
});

test("the config of a Linux desktop gets its own names of the keys", () => {
  assert.equal(configKeys("Control+Alt+Shift+Meta+KeyS"), "Ctrl+Alt+Shift+Super+S");
  assert.equal(configKeys("Control+Shift+Digit2"), "Ctrl+Shift+2");
  assert.equal(configKeys("Alt+F12"), "Alt+F12");
  assert.deepEqual(keyCaps("Ctrl+Super+2", false), ["Ctrl", "Super", "2"]);
});
