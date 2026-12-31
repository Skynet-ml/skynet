import assert from "node:assert/strict";
import { test } from "node:test";

import type { ChatUpdate } from "../../local-engine/types.ts";
import { nextLiveText } from "./live-text.ts";

const frame = (event: string, data: object) =>
  ({ type: "frame", turnId: "t", sequence: 1, frame: { event, data } }) as unknown as ChatUpdate;
const follow = (...updates: ChatUpdate[]) =>
  updates.reduce((last, update) => nextLiveText(last, update), null as ReturnType<typeof nextLiveText>);

void test("the text grows, and a replacement takes the end off first", () => {
  const said = follow(frame("message_patch", { chunk: "Hello wold" }), frame("message_patch", { chunk: "rld", replace: 2 }));
  assert.equal(said?.text, "Hello world");
});

void test("the words after a tool start a new text", () => {
  const said = follow(
    frame("message_patch", { chunk: "First." }),
    frame("tool_start", { id: "1", tool: "Bash", reason: "", arguments: {} }),
    frame("message_patch", { chunk: "Second." }),
  );
  assert.equal(said?.text, "Second.");
});

void test("the words of a subagent are not the agent's", () => {
  const said = follow(frame("message_patch", { chunk: "Mine." }), frame("message_patch", { chunk: "Not mine.", parent_id: "a" }));
  assert.equal(said?.text, "Mine.");
});

void test("a snapshot replaces the text with the last one of the chat", () => {
  const messages = [
    { role: "assistant", frames: [{ event: "message_patch", data: { chunk: "Old." } }] },
    { role: "user", frames: [] },
    {
      role: "assistant",
      frames: [
        { event: "message_patch", data: { chunk: "A." } },
        { event: "tool_start", data: { id: "1" } },
        { event: "message_patch", data: { chunk: "B." } },
      ],
    },
  ];
  const said = follow(frame("message_patch", { chunk: "Lost." }), { type: "snapshot", snapshot: { messages } } as unknown as ChatUpdate);
  assert.equal(said?.text, "B.");
});
