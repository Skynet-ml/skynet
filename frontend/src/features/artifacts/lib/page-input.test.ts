import assert from "node:assert/strict";
import { test } from "node:test";

import type { BrowserPageInput } from "@/features/local-engine/types";

import { createPageInput, KEY_FIELD_TEXT, pagePoint, pictureSize, type PagePlace, type PointerInput } from "./page-input.ts";

// The page is 800 x 400 and its picture fills the width of the box, with a free strip of 100 above and below.
const PLACE: PagePlace = {
  box: { left: 100, top: 50, width: 400, height: 400 },
  picture: { width: 1600, height: 800 },
  page: { width: 800, height: 400 },
};
const NO_KEYS = { altKey: false, ctrlKey: false, metaKey: false, shiftKey: false };

function setup(start: PagePlace | null = PLACE) {
  let place = start;
  const sent: BrowserPageInput[] = [];
  const keyboard: boolean[] = [];
  let waiting: Array<() => void> = [];
  const input = createPageInput({
    place: () => place,
    send: (each) => void sent.push(each),
    later: (run) => void waiting.push(run),
    keyboard: (open) => void keyboard.push(open),
  });
  const pointer = (type: string, clientX: number, clientY: number, more: Partial<PointerInput> = {}) =>
    input.pointer({
      type, pointerId: 1, pointerType: "mouse", isPrimary: true, clientX, clientY,
      button: 0, buttons: type === "pointerdown" ? 1 : 0, timeStamp: 0, ...NO_KEYS, ...more,
    });
  return {
    input, sent, keyboard, pointer,
    take: () => sent.splice(0),
    draw: () => {
      const runs = waiting;
      waiting = [];
      for (const run of runs) run();
    },
    lose: () => void (place = null),
  };
}
const key = (key: string, keyCode: number, more: object = {}) => ({ key, code: key, keyCode, ...NO_KEYS, ...more });

test("a place on the screen becomes a place on the page, and the free strips are not the page", () => {
  assert.deepEqual(pagePoint(PLACE, 300, 250, false), { x: 400, y: 200, scale: 2 });
  assert.equal(pagePoint(PLACE, 300, 100, false), null);
  assert.deepEqual(pagePoint(PLACE, 300, 100, true), { x: 400, y: 0, scale: 2 });
});

test("a little smaller box keeps the picture size", () => {
  const old = { width: 1000, height: 1000 };
  assert.deepEqual(pictureSize(old, 900, 1100), { width: 1000, height: 1100 });
  assert.deepEqual(pictureSize(old, 850, 999), { width: 850, height: 1000 });
  assert.deepEqual(pictureSize(null, 10, 20), { width: 10, height: 20 });
});

test("moves join until the next picture, and a press sends the last move first", () => {
  const { pointer, draw, take } = setup();
  pointer("pointermove", 200, 250);
  pointer("pointermove", 300, 250);
  assert.deepEqual(take(), []);
  draw();
  const move = { type: "mouse", action: "move", x: 400, y: 200, button: "none", buttons: 0, clickCount: 0, modifiers: 0 };
  assert.deepEqual(take(), [move]);
  pointer("pointermove", 300, 250);
  pointer("pointerdown", 300, 250, { shiftKey: true });
  pointer("pointerup", 300, 250);
  assert.deepEqual(take(), [
    move,
    { ...move, action: "down", button: "left", buttons: 1, clickCount: 1, modifiers: 8 },
    { ...move, action: "up", button: "left", buttons: 0, clickCount: 1 },
  ]);
  pointer("pointerdown", 301, 250, { timeStamp: 200 });
  assert.equal((take()[0] as { clickCount: number }).clickCount, 2);
});

test("a press in the free strip does nothing, and a drag that leaves the page stays at its edge", () => {
  const { pointer, take } = setup();
  pointer("pointerdown", 300, 60);
  pointer("pointerup", 300, 60);
  assert.deepEqual(take(), []);
  pointer("pointerdown", 300, 250);
  pointer("pointerup", 900, 250);
  assert.deepEqual(take().map((each) => (each as { x: number }).x), [400, 800]);
});

test("a finger scrolls the page, and a tap clicks and opens the keyboard only for a text field", () => {
  const { input, pointer, take, draw, keyboard } = setup();
  const finger = { pointerType: "touch" };
  pointer("pointerdown", 300, 250, finger);
  pointer("pointermove", 300, 230, finger);
  pointer("pointerup", 300, 230, finger);
  draw();
  assert.deepEqual(take(), [
    { type: "probe", x: 400, y: 200 },
    { type: "wheel", x: 400, y: 160, deltaX: 0, deltaY: 40, modifiers: 0 },
  ]);
  pointer("pointerdown", 300, 250, finger);
  pointer("pointerup", 300, 250, finger);
  assert.deepEqual(take().map((each) => ("action" in each ? each.action : each.type)), ["probe", "move", "down", "up"]);
  assert.deepEqual(keyboard, []);
  input.probed({ x: 400, y: 200, editable: true }, 10);
  assert.deepEqual(keyboard, [true]);
});

test("the keys go to the page, but the paste and the shortcuts of the app stay", () => {
  const { input, take } = setup();
  assert.equal(input.key("down", key("a", 65)), true);
  assert.deepEqual(take(), [{ type: "key", action: "down", key: "a", code: "a", keyCode: 65, text: "a", modifiers: 0 }]);
  // The field changes too, and that is the same text.
  input.field(`${KEY_FIELD_TEXT}a`, "insertText");
  assert.deepEqual(take(), []);
  assert.equal(input.key("down", key("v", 86, { metaKey: true })), false);
  assert.deepEqual(take(), []);
  input.field(`${KEY_FIELD_TEXT}שלום`, "insertFromPaste");
  assert.deepEqual(take(), [{ type: "text", text: "שלום" }]);
  assert.equal(input.key("down", key("k", 75, { metaKey: true })), false);
  assert.equal(input.key("down", key("c", 67, { metaKey: true })), true);
});

test("a phone keyboard writes and deletes through the field", () => {
  const { input, take } = setup();
  assert.equal(input.key("down", key("Unidentified", 229)), false);
  input.field(`${KEY_FIELD_TEXT}ab`, "insertText");
  input.field("", "deleteContentBackward");
  assert.deepEqual(take().map((each) => ("text" in each ? each.text : "key" in each ? each.key : "")), ["ab", "Backspace", "Backspace"]);
});

test("a window that loses the keys lets go of each key and button that is down", () => {
  const { input, pointer, take } = setup();
  pointer("pointerdown", 300, 250);
  input.key("down", key("Shift", 16, { shiftKey: true }));
  take();
  input.release();
  assert.deepEqual(take().map((each) => [each.type, (each as { action: string }).action]), [["mouse", "up"], ["key", "up"]]);
  input.release();
  assert.deepEqual(take(), []);
});

test("nothing goes to a page that the user does not control", () => {
  const { input, pointer, take, draw, lose } = setup();
  pointer("pointermove", 300, 250);
  lose();
  input.clear();
  pointer("pointerdown", 300, 250);
  assert.equal(input.key("down", key("a", 65)), false);
  assert.equal(input.wheel({ ...NO_KEYS, clientX: 300, clientY: 250, deltaX: 0, deltaY: 1, deltaMode: 0 }), false);
  input.field("x", "insertText");
  draw();
  assert.deepEqual(take(), []);
});
