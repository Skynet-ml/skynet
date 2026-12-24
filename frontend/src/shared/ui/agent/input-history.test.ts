/** Tests for the composer's Up/Down recall of sent messages. */

import assert from "node:assert/strict";
import test from "node:test";

import { HISTORY_IDLE, historyKeyDirection, sentHistory, stepHistory, type HistoryNav } from "./input-history.ts";
import type { AgentMessage } from "./types.ts";

const key = (k: string, mods: Partial<{ shiftKey: boolean; altKey: boolean; ctrlKey: boolean; metaKey: boolean }> = {}) => ({
  key: k,
  shiftKey: false,
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  ...mods,
});

const caret = (value: string, at: number, end = at) => ({ value, selectionStart: at, selectionEnd: end });

const entry = (text: string) => ({ text, tags: [], parts: [] });
/** `stepHistory` on texts without tags. */
function stepText(texts: string[], nav: HistoryNav, value: string, direction: "older" | "newer") {
  const step = stepHistory(texts.map(entry), nav, entry(value), direction);
  return step && { nav: step.nav, value: step.entry.text };
}

test("sentHistory keeps visible user messages, oldest first, without repeats in a row", () => {
  const messages: AgentMessage[] = [
    { role: "user", content: "kickoff", hidden: true },
    { role: "user", content: "first" },
    { role: "assistant", content: "reply" },
    { role: "user", content: "first" },
    { role: "user", content: "   " },
    { role: "user", content: "second" },
    { role: "user", content: "first" },
    { role: "user", content: "check the build", scheduled: { title: "Build" } },
  ];
  assert.deepEqual(sentHistory(messages).map(({ text }) => text), ["first", "second", "first"]);
  assert.deepEqual(sentHistory(undefined), []);
});

test("sentHistory keeps two messages in a row with one text and different tags", () => {
  const tags = [{ value: "m", label: "M", at: [[0, 2]] as const }];
  const sent = (modelTags?: typeof tags): AgentMessage => ({ role: "user", content: "@M", modelTags });
  assert.deepEqual(sentHistory([sent(tags), sent(tags), sent()]), [
    { text: "@M", tags, parts: [] },
    { text: "@M", tags: [], parts: [] },
  ]);
});

test("a recalled message carries the places that the user did not write, and they tell two texts apart", () => {
  const messages: AgentMessage[] = [
    { role: "user", content: "$deploy", modelParts: [[0, 7]] },
    { role: "user", content: "$deploy" },
  ];
  const entries = sentHistory(messages);
  assert.deepEqual(entries.map(({ parts }) => parts), [[[0, 7]], []]);
  const last = stepHistory(entries, HISTORY_IDLE, entry("mine"), "older")!;
  const first = stepHistory(entries, last.nav, last.entry, "older")!;
  assert.deepEqual(first.entry, entries[0]);
  assert.deepEqual(stepHistory(entries, first.nav, first.entry, "newer")?.entry, entries[1]);
});

test("historyKeyDirection: Up only on the first line, Down only on the last line", () => {
  assert.equal(historyKeyDirection(key("ArrowUp"), caret("", 0)), "older");
  assert.equal(historyKeyDirection(key("ArrowUp"), caret("one\ntwo", 2)), "older");
  assert.equal(historyKeyDirection(key("ArrowUp"), caret("one\ntwo", 5)), null);
  assert.equal(historyKeyDirection(key("ArrowDown"), caret("one\ntwo", 5)), "newer");
  assert.equal(historyKeyDirection(key("ArrowDown"), caret("one\ntwo", 1)), null);
  assert.equal(historyKeyDirection(key("ArrowDown"), caret("", 0)), "newer");
});

test("historyKeyDirection ignores modifiers, selections and other keys", () => {
  assert.equal(historyKeyDirection(key("ArrowUp", { shiftKey: true }), caret("", 0)), null);
  assert.equal(historyKeyDirection(key("ArrowUp", { metaKey: true }), caret("", 0)), null);
  assert.equal(historyKeyDirection(key("ArrowUp", { altKey: true }), caret("", 0)), null);
  assert.equal(historyKeyDirection(key("ArrowUp", { ctrlKey: true }), caret("", 0)), null);
  assert.equal(historyKeyDirection(key("ArrowUp"), caret("abc", 0, 2)), null);
  assert.equal(historyKeyDirection(key("ArrowLeft"), caret("", 0)), null);
});

test("stepHistory walks back newest first and forward to the saved draft", () => {
  const entries = ["a", "b", "c"];
  let nav = HISTORY_IDLE;
  let value = "my draft";
  const seen: string[] = [];
  for (let i = 0; i < 3; i++) {
    const step = stepText(entries, nav, value, "older");
    assert.ok(step);
    ({ nav, value } = step);
    seen.push(value);
  }
  assert.deepEqual(seen, ["c", "b", "a"]);
  assert.equal(stepText(entries, nav, value, "older"), null, "stops at the oldest entry");

  const forward: string[] = [];
  for (let i = 0; i < 3; i++) {
    const step = stepText(entries, nav, value, "newer");
    assert.ok(step);
    ({ nav, value } = step);
    forward.push(value);
  }
  assert.deepEqual(forward, ["b", "c", "my draft"]);
  assert.deepEqual(nav, HISTORY_IDLE);
  assert.equal(stepText(entries, nav, value, "newer"), null, "nothing newer than the draft");
});

test("stepHistory does nothing with no history", () => {
  assert.equal(stepText([], HISTORY_IDLE, "", "older"), null);
  assert.equal(stepText([], HISTORY_IDLE, "", "newer"), null);
});

test("an edited entry becomes the new draft", () => {
  const entries = ["a", "b"];
  const first = stepText(entries, HISTORY_IDLE, "", "older");
  assert.ok(first);
  assert.equal(first.value, "b");
  // The user edits the recalled "b", then browses again.
  const older = stepText(entries, first.nav, "b edited", "older");
  assert.ok(older);
  assert.equal(older.value, "b", "browsing restarts from the newest entry");
  const back = stepText(entries, older.nav, older.value, "newer");
  assert.ok(back);
  assert.equal(back.value, "b edited", "the edit is kept as the draft");
});

const RECALLED = { value: "m", label: "M", effort: "high", at: [[4, 6]] as const };
for (const [name, before, after] of [
  ["a new tag", [], [RECALLED]],
  ["a removed tag", [RECALLED], []],
  ["another effort", [RECALLED], [{ ...RECALLED, effort: "low" }]],
  ["another model", [RECALLED], [{ ...RECALLED, value: "n" }]],
  ["another of two equal names", [RECALLED], [{ ...RECALLED, at: [[7, 9]] as const }]],
] as const)
  test(`a recalled entry with ${name} becomes the new draft`, () => {
    const text = "ask @M @M";
    const entries = [entry("a"), { text, tags: before }];
    const recalled = stepHistory(entries, HISTORY_IDLE, entry(""), "older")!;
    const edited = { text, tags: after };
    const older = stepHistory(entries, recalled.nav, edited, "older")!;
    assert.deepEqual(older.entry, entries[1], "browsing restarts from the newest entry");
    assert.deepEqual(stepHistory(entries, older.nav, older.entry, "newer")!.entry, edited);
  });

test("a recalled entry with the same tags browses on", () => {
  const { at, effort, label, value } = RECALLED;
  const entries = [entry("a"), { text: "ask @M", tags: [RECALLED] }];
  const recalled = stepHistory(entries, HISTORY_IDLE, entry(""), "older")!;
  const now = { text: "ask @M", tags: [{ at, effort, label, value }] };
  assert.equal(stepHistory(entries, recalled.nav, now, "older")!.entry.text, "a");
});

test("a sent message resets browsing", () => {
  const entries = ["a", "b"];
  const first = stepText(entries, HISTORY_IDLE, "", "older");
  assert.ok(first);
  // The recalled "b" was sent again (a repeat in a row adds no entry) and the composer is empty.
  const after = stepText(entries, first.nav, "", "older");
  assert.ok(after);
  assert.equal(after.value, "b");
  assert.equal(stepText(entries, first.nav, "", "newer"), null);
});

test("a message that arrives while browsing keeps the draft", () => {
  const first = stepText(["a", "b", "c"], HISTORY_IDLE, "my draft", "older");
  assert.ok(first);
  assert.equal(first.value, "c");
  // A queued follow-up auto-sends, so the transcript grows while "c" is shown.
  const grown = ["a", "b", "c", "d"];
  const newer = stepText(grown, first.nav, first.value, "newer");
  assert.ok(newer);
  assert.equal(newer.value, "d");
  const back = stepText(grown, newer.nav, newer.value, "newer");
  assert.ok(back);
  assert.equal(back.value, "my draft");
});
