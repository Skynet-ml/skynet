import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097 -- node's strip-types runner needs the .ts extension
import { chatShortcut, commandShortcut, RECENT_CHAT_LIMIT, recentChats, steppedChat } from "./chat-shortcuts.ts";

const press = (key: string, code: string, more: object = {}) => ({
  key,
  code,
  shiftKey: false,
  altKey: false,
  ctrlKey: false,
  metaKey: true,
  ...more,
});

test("the chat keys work, on a Hebrew layout too", () => {
  const shift = { shiftKey: true };
  assert.deepEqual(chatShortcut(press("n", "KeyN"), false, true), { type: "new" });
  assert.deepEqual(chatShortcut(press("מ", "KeyN"), false, true), { type: "new" });
  assert.deepEqual(chatShortcut(press("O", "KeyO", shift), false, true), { type: "new" });
  assert.deepEqual(chatShortcut(press("b", "KeyB"), false, true), { type: "toggle-sidebar" });
  assert.deepEqual(chatShortcut(press("{", "BracketLeft", shift), false, true), { type: "step", by: -1 });
  assert.deepEqual(chatShortcut(press("}", "BracketRight", shift), false, true), { type: "step", by: 1 });
  assert.deepEqual(chatShortcut(press("P", "KeyP", shift), false, true), { type: "pin" });
  assert.deepEqual(chatShortcut(press("U", "KeyU", shift), false, true), { type: "unread" });
});

test("a number jumps only in the desktop app, where no browser tab owns it", () => {
  assert.deepEqual(chatShortcut(press("3", "Digit3"), true, true), { type: "jump", index: 2 });
  assert.equal(chatShortcut(press("3", "Digit3"), false, true), null);
});

test("the keys that others own stay free", () => {
  const shift = { shiftKey: true };
  for (const event of [
    press("k", "KeyK"),
    press("f", "KeyF"),
    press("s", "KeyS"),
    press("d", "KeyD", shift),
    press("a", "KeyA", shift),
    press("[", "BracketLeft"),
    press("n", "KeyN", { metaKey: false }),
    press("n", "KeyN", { altKey: true }),
    press("n", "KeyN", { ctrlKey: true }),
  ])
    assert.equal(chatShortcut(event, true, true), null, event.code);
});

test("only the command key of the system counts: Cmd on a Mac, Ctrl elsewhere", () => {
  const ctrl = press("b", "KeyB", { metaKey: false, ctrlKey: true });
  const cmd = press("b", "KeyB");
  assert.equal(chatShortcut(ctrl, false, true), null);
  assert.deepEqual(chatShortcut(ctrl, false, false), { type: "toggle-sidebar" });
  assert.equal(chatShortcut(cmd, false, false), null);
  assert.deepEqual(chatShortcut(cmd, false, true), { type: "toggle-sidebar" });
});

test("a step stops at the ends, and starts at an end when no listed chat is open", () => {
  const ids = ["a", "b", "c"];
  assert.equal(steppedChat(ids, "a", 1), "b");
  assert.equal(steppedChat(ids, "a", -1), null);
  assert.equal(steppedChat(ids, "c", 1), null);
  assert.equal(steppedChat(ids, null, 1), "a");
  assert.equal(steppedChat(ids, "gone", -1), "c");
  assert.equal(steppedChat([], null, 1), null);
});

test("the switcher lists the opened chats first, then the latest ones, with no deleted chat", () => {
  const chats = [
    { id: "a", updatedAt: "2026-01-01" },
    { id: "b", updatedAt: "2026-01-03" },
    { id: "c", updatedAt: "2026-01-02" },
  ];
  assert.deepEqual(
    recentChats(["c", "gone"], chats).map((chat) => chat.id),
    ["c", "b", "a"],
  );
  const many = Array.from({ length: 20 }, (_, i) => ({ id: String(i) }));
  assert.equal(recentChats([], many).length, RECENT_CHAT_LIMIT);
});

test("a command of the user's own keys gives its chat shortcut", () => {
  assert.deepEqual(commandShortcut("thread.jump.9"), { type: "jump", index: 8 });
  assert.deepEqual(commandShortcut("thread.popout"), { type: "pop-out" });
  assert.deepEqual(commandShortcut("editor.openFavorite"), { type: "editor" });
  assert.equal(commandShortcut("terminal.split"), null);
  assert.equal(commandShortcut(null), null);
});
