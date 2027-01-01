/** Work that outlives its turn, and the goal of the chat: live and from the stored history. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ChatStreamFrame } from "../src/chat-stream.ts";
import { FrameBuilder } from "../src/frames.ts";
import { DateTime, type T3Projection } from "../src/t3.ts";

const at = (ms: number) => DateTime.makeUnsafe(ms);

const command = (change: object = {}) => ({
  id: "server", runId: "run", nodeId: "node", type: "command_execution", status: "running", input: "npm run dev", output: "", title: null,
  parentItemId: null, nativeItemRef: null, startedAt: at(1), completedAt: null, ...change,
});
const agent = (change: object = {}) => ({
  id: "agent", runId: "run", nodeId: "node", type: "subagent", status: "running", prompt: "Look", result: null, title: "Look", origin: "provider_native",
  parentItemId: null, nativeItemRef: null, startedAt: at(1), completedAt: null, ...change,
});
const run = (change: object = {}) => ({
  id: "run", status: "running", activeAttemptId: null, startedAt: at(1), completedAt: null, modelSelection: { model: "m" }, ...change,
});
const ENDED = run({ status: "completed", completedAt: at(10) });

const project = (items: ReadonlyArray<object>, runs: ReadonlyArray<object>, goal?: object | null) =>
  ({
    visibleTurnItems: items.map((item) => ({ item })), turnItems: items, runs, runtimeRequests: [], nodes: [], providerTurns: [], messages: [], attempts: [],
    providerThreads: [{ id: "native", goal: goal ?? null }], thread: { id: "chat", activeProviderThreadId: "native" },
  }) as unknown as T3Projection;

const next = (builder: FrameBuilder, projection: T3Projection): ReadonlyArray<ChatStreamFrame> => builder.next(projection).map(({ frame }) => frame);
const names = (frames: ReadonlyArray<ChatStreamFrame>) => frames.map((frame) => frame.event);

test("a command and a subagent that go on after the turn end later, each with its own result", () => {
  const builder = new FrameBuilder();
  next(builder, project([command(), agent()], [run()]));
  const end = next(builder, project([command(), agent()], [ENDED]));
  assert.deepEqual(names(end), ["tool_end", "tool_end", "done", "turn_end"]);
  assert.deepEqual(end.slice(0, 2).map((frame) => frame.event === "tool_end" && [frame.data.id, frame.data.background, frame.data.stoppable]), [["server", true, false], ["agent", true, true]]);

  assert.deepEqual(next(builder, project([command({ status: "failed", exitCode: 1, output: "port in use", completedAt: at(20) }), agent()], [ENDED])), [
    { event: "background_end", data: { id: "server", backgroundEnd: "failed", backgroundEndedAt: 20, backgroundExitCode: 1, backgroundOutput: "port in use" } },
  ]);
  const stopped = project([command({ status: "failed" }), agent({ status: "interrupted", result: "Half", completedAt: at(30) })], [ENDED]);
  assert.deepEqual(next(builder, stopped).at(-1), { event: "background_end", data: { id: "agent", backgroundEnd: "cancelled", backgroundEndedAt: 30, backgroundReport: "Half" } });
});

test("a chat opened later shows the same background work, and a call that ended in its turn stays a normal call", () => {
  const late = next(new FrameBuilder(), project([command({ status: "completed", output: "bye", completedAt: at(20) })], [ENDED]));
  assert.deepEqual(names(late), ["tool_start", "tool_end", "background_end", "done", "turn_end"]);
  const normal = next(new FrameBuilder(), project([command({ status: "completed", output: "bye", completedAt: at(5) })], [ENDED]));
  assert.deepEqual(names(normal), ["tool_start", "tool_end", "done", "turn_end"]);
  assert.ok(normal[1]!.event === "tool_end" && normal[1]!.data.background === undefined);
});

test("the goal is sent once for each change, and its end removes the line", () => {
  const builder = new FrameBuilder();
  const goal = { objective: "All tests pass", status: "active", tokensUsed: 1 };
  assert.deepEqual(next(builder, project([], [run()], goal)), [{ event: "goal_update", data: { objective: "All tests pass", status: "active" } }]);
  assert.deepEqual(next(builder, project([], [run()], { ...goal, tokensUsed: 9 })), []);
  assert.deepEqual(next(builder, project([], [run()], { ...goal, status: "paused" })), [{ event: "goal_update", data: { objective: "All tests pass", status: "paused" } }]);
  assert.deepEqual(next(builder, project([], [run()], null)), [{ event: "goal_update", data: { objective: "", status: "" } }]);
});

test("a notice says when it continues the block of the user's message", () => {
  const user = (runId: string) => ({ id: `ask-${runId}`, runId, type: "user_message", status: "completed", text: "Go", parentItemId: null });
  const note = (runId: string, source: object, change: object = {}) => ({
    id: `note-${runId}`, runId, type: "notification", status: "completed", summary: runId, source, outcome: "completed", parentItemId: null, ...change,
  });
  const wakes = (...items: object[]) =>
    next(new FrameBuilder(), project(items, [])).flatMap((frame) => (frame.event === "provider_notice" ? [[frame.data.message, frame.data.wake === true]] : []));
  const task = agent({ subagentId: "task", childThreadId: "child" });

  assert.deepEqual(wakes(user("run"), task, note("w1", { kind: "delegated_task", taskIds: ["task"] })), [["w1", true]]);
  assert.deepEqual(wakes(user("run"), task, note("w1", { kind: "subagent", childThreadId: "child" })), [["w1", true]]);
  assert.deepEqual(wakes(user("run"), note("w1", { kind: "subagent" }, { sourceRunId: "run" })), [["w1", true]]);
  // A pull request update names no turn. It continues the one above, and so does the next one.
  assert.deepEqual(wakes(user("run"), note("w1", { kind: "monitor" }), note("w2", { kind: "monitor" })), [["w1", true], ["w2", true]]);
  // A task that a wake turn started belongs to the same block.
  assert.deepEqual(
    wakes(user("run"), note("w1", { kind: "monitor" }), agent({ subagentId: "late", runId: "w1" }), note("w2", { kind: "delegated_task", taskIds: ["late"] })),
    [["w1", true], ["w2", true]],
  );

  // Another turn, an update of a task, an unknown task, a command, and a notice inside its own turn.
  assert.deepEqual(wakes(user("run"), task, user("two"), note("w1", { kind: "delegated_task", taskIds: ["task"] })), [["w1", false]]);
  for (const outcome of ["updated", "unknown"]) assert.deepEqual(wakes(user("run"), task, note("w1", { kind: "delegated_task", taskIds: ["task"] }, { outcome })), [["w1", false]]);
  assert.deepEqual(wakes(user("run"), task, note("w1", { kind: "delegated_task", taskIds: ["task", "other"] })), [["w1", false]]);
  assert.deepEqual(wakes(user("run"), note("w1", { kind: "command" })), [["w1", false]]);
  assert.deepEqual(wakes(user("run"), note("run", { kind: "monitor" })), [["run", false]]);
  assert.deepEqual(wakes(note("w1", { kind: "monitor" })), [["w1", false]]);
});
