import assert from "node:assert/strict";
import test from "node:test";

import type { AgentMessage } from "@/shared/ui/agent/types";

import { withBackgroundEnd, withSubagentWaiting } from "./background-end.ts";

const end = { id: "a", backgroundEnd: "completed", backgroundEndedAt: 9, backgroundReport: "The answer." };
const early = { kind: "text", text: "I look.", at: 1, end: 2, tools: 0 };
const call = (id: string, payload: Record<string, unknown>) =>
  ({ id, tool: "Agent", reason: "", status: "done", startedAt: 1, endedAt: 2, payload }) as const;
const chat = (transcript: unknown[]): AgentMessage[] => [
  { role: "assistant", content: "", toolCalls: [call("a", { kind: "subagent", transcript }), call("a/1", { parentId: "a" })] },
  { role: "user", content: "next" },
];

test("a background agent's report ends its transcript, as the saved call has it", () => {
  const messages = chat([early]);
  const next = withBackgroundEnd(messages, end);
  assert.deepEqual(next[0]!.toolCalls![0]!.payload, {
    kind: "subagent",
    backgroundEnd: "completed",
    backgroundEndedAt: 9,
    transcript: [early, { kind: "text", text: "The answer.", at: 9, end: 9, tools: 1 }],
  });
  assert.equal(next[1], messages[1], "other messages stay the same objects");
});

test("a report that the transcript already ends with shows once, and an unknown call changes nothing", () => {
  const messages = chat([{ ...early, text: "The answer.\n" }]);
  const payload = withBackgroundEnd(messages, end)[0]!.toolCalls![0]!.payload;
  assert.equal((payload!.transcript as unknown[]).length, 1);
  assert.equal(withBackgroundEnd(messages, { ...end, id: "z" }), messages);
});

test("a subagent's wait for memory goes on its call only, and off when it starts", () => {
  const messages = chat([]);
  const waits = withSubagentWaiting(messages, "a", true);
  assert.equal(waits[0]!.toolCalls![0]!.payload!.waiting, true);
  assert.equal(waits[0]!.toolCalls![0]!.payload!.kind, "subagent", "the rest of the call stays");
  assert.equal(waits[0]!.toolCalls![1], messages[0]!.toolCalls![1]);
  assert.equal(waits[1], messages[1]);
  assert.equal(withSubagentWaiting(waits, "a", false)[0]!.toolCalls![0]!.payload!.waiting, false);
  assert.equal(withSubagentWaiting(messages, "z", true), messages);
});
