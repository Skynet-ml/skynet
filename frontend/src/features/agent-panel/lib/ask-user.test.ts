import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentMessage } from "@/shared/ui/agent/types";

import { answeredQuestion, askedChoices } from "./ask-user.ts";

const options = [
  { label: "Exact match", description: "Score 1 only for the same text." },
  { label: "Judge model", description: "" },
];
const asked = (status: "done" | "running" | "error", result: unknown): AgentMessage => ({
  role: "assistant",
  content: "Which measure?",
  toolCalls: [
    {
      id: "1",
      tool: "ask_user",
      reason: "",
      status,
      startedAt: 0,
      endedAt: 1,
      payload: { result },
    },
  ],
});

test("askedChoices returns the options of the question that ends the chat", () => {
  assert.deepEqual(
    askedChoices([{ role: "user", content: "hi" }, asked("done", { question: "Which?", options })]),
    options,
  );
});

test("askedChoices hides once the user replied or while the call runs", () => {
  assert.equal(
    askedChoices([asked("done", { options }), { role: "user", content: "Exact match" }]),
    null,
  );
  assert.equal(askedChoices([asked("running", { options })]), null);
  assert.equal(askedChoices([]), null);
});

test("askedChoices ignores a refused call and malformed options", () => {
  assert.equal(askedChoices([asked("done", "Not shown: send one question")]), null);
  assert.equal(
    askedChoices([asked("done", { options: [{ label: "Only one" }, { label: " " }, 3] })]),
    null,
  );
  assert.deepEqual(
    askedChoices([asked("done", { options: [{ label: " A " }, { label: "B", description: 4 }] })]),
    [
      { label: "A", description: "" },
      { label: "B", description: "" },
    ],
  );
});

test("answeredQuestion pairs a picked answer with its question", () => {
  const chat: AgentMessage[] = [
    asked("done", { question: "Which measure?", options }),
    { role: "user", content: "Judge model" },
  ];
  assert.deepEqual(answeredQuestion(chat, 1), { question: "Which measure?", answer: "Judge model" });
});

test("answeredQuestion skips hidden messages and ignores a typed reply", () => {
  const hidden: AgentMessage = { role: "user", content: "note", hidden: true };
  const shown = asked("done", { question: "Which measure?", options });
  assert.deepEqual(answeredQuestion([shown, hidden, { role: "user", content: "Exact match" }], 2), {
    question: "Which measure?",
    answer: "Exact match",
  });
  assert.equal(answeredQuestion([shown, { role: "user", content: "Something else" }], 1), null);
  assert.equal(answeredQuestion([{ role: "user", content: "Exact match" }], 0), null);
});

test("answeredQuestion keeps a reply with an attachment as a normal message", () => {
  const image = { id: "m1", name: "a.png", kind: "image" as const, url: "blob:a" };
  const chat: AgentMessage[] = [
    asked("done", { question: "Which measure?", options }),
    { role: "user", content: "Judge model", media: [image] },
  ];
  assert.equal(answeredQuestion(chat, 1), null);
});
