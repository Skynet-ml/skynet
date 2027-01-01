import assert from "node:assert/strict";
import { beforeEach, test, mock } from "node:test";

import { createAnnouncer } from "./announcer.ts";
import type { ChatMoment } from "./chat-moment.ts";

const base: ChatMoment = { chat: "a", state: "idle", request: null, messages: [], steps: [] };
let said: string[];
let announcer: ReturnType<typeof createAnnouncer>;

mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });

beforeEach(() => {
  said = [];
  announcer = createAnnouncer((text) => said.push(text), {
    status: (state) => (state === "idle" ? null : state),
    thinking: () => "thinking",
    more: () => "more",
  });
});

void test("a chat that opens is silent, also in the middle of a turn", () => {
  announcer.update({ ...base, state: "working", messages: [{ id: "1", text: "old" }] }, "everything");
  announcer.update({ ...base, chat: "b", state: "done" }, "everything");
  announcer.update({ ...base, chat: "b", state: "stopped" }, "everything");
  assert.deepEqual(said, []);
});

void test("tells the start, each new request and the end", () => {
  announcer.update(base, "status");
  announcer.update({ ...base, state: "working" }, "status");
  announcer.update({ ...base, state: "approval", request: "1" }, "status");
  announcer.update({ ...base, state: "approval", request: "1" }, "status");
  announcer.update({ ...base, state: "approval", request: "2" }, "status");
  announcer.update({ ...base, state: "done" }, "status");
  assert.deepEqual(said, ["working", "approval", "approval", "done"]);
});

void test("messages wait for their level, and come with the status in one text", () => {
  const messages = [{ id: "1", text: "I found it" }];
  announcer.update({ ...base, state: "working" }, "status");
  announcer.update({ ...base, state: "working", messages }, "status");
  announcer.update({ ...base, state: "working", messages }, "messages");
  assert.deepEqual(said, []);
  announcer.update(
    { ...base, state: "input", request: "q", messages: [...messages, { id: "2", text: "Which one" }] },
    "messages",
  );
  assert.deepEqual(said, ["Which one. input"]);
});

void test("steps are told one at a time, and a newer step replaces one that waits", () => {
  const step = (id: string) => ({ id, label: `step ${id}` });
  announcer.update({ ...base, state: "working" }, "everything");
  announcer.update({ ...base, state: "working", steps: [step("1")] }, "everything");
  announcer.update({ ...base, state: "working", steps: [step("1"), step("2")] }, "everything");
  announcer.update(
    { ...base, state: "working", steps: [step("1"), step("2"), { id: "3", label: null }] },
    "everything",
  );
  assert.deepEqual(said, ["step 1"]);
  mock.timers.tick(2000);
  assert.deepEqual(said, ["step 1", "thinking"]);
});

void test("a step that waits is dropped when the turn ends", () => {
  const steps = [{ id: "1", label: "one" }];
  announcer.update({ ...base, state: "working" }, "everything");
  announcer.update({ ...base, state: "working", steps }, "everything");
  announcer.update(
    { ...base, state: "working", steps: [...steps, { id: "2", label: "two" }] },
    "everything",
  );
  announcer.update({ ...base, state: "failed" }, "everything");
  mock.timers.tick(20_000);
  assert.deepEqual(said, ["one", "failed"]);
});
