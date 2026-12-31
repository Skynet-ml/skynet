import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { pairMessages, WAKE_TEXT } from "./transcript-pairs.ts";

const user = (content: string, hidden = false) => ({ role: "user" as const, content, hidden });
const agent = (content: string) => ({ role: "assistant" as const, content });

test("replies after hidden turns join the block of the user's message", () => {
  const pairs = pairMessages([
    user("set up a run"),
    agent("a"),
    user("next screen", true),
    agent("b"),
    user("next screen", true),
    agent("c"),
  ]);
  assert.equal(pairs.length, 1);
  assert.equal(pairs[0]?.user?.msg.content, "set up a run");
  assert.equal(pairs[0]?.agent?.content, "c");
  assert.deepEqual(
    pairs[0]?.earlier.map((m) => m.content),
    ["a", "b"],
  );
});

test("a visible user message starts a new block", () => {
  const pairs = pairMessages([user("one"), agent("a"), user("two"), agent("b")]);
  assert.deepEqual(
    pairs.map((p) => [p.user?.msg.content, p.agent?.content, p.earlier.length]),
    [
      ["one", "a", 0],
      ["two", "b", 0],
    ],
  );
});

test("a hidden opening turn starts a block with no user bubble", () => {
  const pairs = pairMessages([user("hi", true), agent("a"), user("go", true), agent("b")]);
  assert.equal(pairs.length, 1);
  assert.equal(pairs[0]?.user, null);
  assert.deepEqual(
    pairs[0]?.earlier.map((m) => m.content),
    ["a"],
  );
});

test("a block keeps its key as replies join it", () => {
  const first = pairMessages([user("one"), agent("a")]);
  const later = pairMessages([user("one"), agent("a"), user("go", true), agent("b")]);
  assert.equal(later[0]?.key, first[0]?.key);
});

test("a user message with no reply yet is its own block", () => {
  const pairs = pairMessages([user("one"), agent("a"), user("two")]);
  assert.equal(pairs.length, 2);
  assert.equal(pairs[1]?.agent, null);
  assert.equal(pairs[1]?.user?.index, 2);
});

test("a real reply before a background wake is kept, a short update between wakes is not", () => {
  const long = "word ".repeat(100);
  const pairs = pairMessages([
    user("fix it"),
    agent("I started two agents."),
    user(WAKE_TEXT, true),
    agent("One is done."),
    user(WAKE_TEXT, true),
    agent(long),
    user(WAKE_TEXT, true),
    agent("All done."),
  ]);
  assert.equal(pairs.length, 1);
  assert.deepEqual(pairs[0]?.kept, [0, 2]);
});

test("a reply before a wizard's hidden turn is not kept", () => {
  const pairs = pairMessages([user("one"), agent("a"), user("next screen", true), agent("b")]);
  assert.equal(pairs[0]?.kept, undefined);
});

test("the wake text is the one the chat sends", () => {
  const source = readFileSync(
    new URL("../../../features/agent-panel/lib/screen-agent.ts", import.meta.url),
    "utf8",
  );
  assert.ok(source.includes(`BACKGROUND_WAKE = "${WAKE_TEXT}"`));
});

const wake = (content: string, more: object = {}) => ({
  ...agent(content),
  notices: [{ level: "info", wake: true }],
  ...more,
});
const shown = (pairs: ReturnType<typeof pairMessages>) =>
  pairs.map((p) => [p.earlier.map((m) => m.content), p.agent?.content, p.kept]);

test("with the switch off, each background update stays its own block", () => {
  const pairs = pairMessages([user("ship it"), agent("Launched."), wake("Checks run."), wake("Merged.")]);
  assert.equal(pairs.length, 3);
});

test("with the switch on, short updates that a newer reply replaced fold, and the first answer stays", () => {
  const long = "word ".repeat(100);
  const chart = "![chart](a.png)";
  const messages = [user("ship it"), agent("Launched."), wake("Checks run."), wake(long), wake(chart), wake("Merged.")];
  assert.deepEqual(shown(pairMessages(messages, true)), [
    [["Launched.", "Checks run.", long, chart], "Merged.", [0, 2, 3]],
  ]);
});

test("an empty first reply does not take the place of the first answer", () => {
  const messages = [user("go"), agent(""), wake("Started."), wake("Halfway."), wake("Done.")];
  assert.deepEqual(shown(pairMessages(messages, true)), [[["", "Started.", "Halfway."], "Done.", [1]]]);
});

test("the reply before a background update stays in view until the new reply ends", () => {
  const messages = [user("go"), agent("Launched."), wake("Hal")];
  assert.equal(pairMessages(messages, true, true).length, 2);
  assert.equal(pairMessages(messages, true, false).length, 1);
  assert.equal(pairMessages([user("go"), agent("Launched."), wake("")], true).length, 2);
});

test("a message of the user, a request card and a problem keep the blocks apart", () => {
  assert.equal(pairMessages([user("go"), agent("a"), user("and?"), wake("b")], true).length, 2);
  assert.equal(pairMessages([user("go"), { ...agent("a"), requests: [{}] }, wake("b")], true).length, 2);
  assert.equal(pairMessages([user("go"), { ...agent("a"), proposedPlan: true }, wake("b")], true).length, 2);
  assert.equal(pairMessages([user("go"), { ...agent("a"), notices: [{ level: "error" }] }, wake("b")], true).length, 2);
});
