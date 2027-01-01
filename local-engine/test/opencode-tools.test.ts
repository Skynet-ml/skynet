/** OpenCode asks about a tool by its name only. A card of a Skynet tool must name the exact call, or stay the CLI's own card. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ChatStreamFrame } from "../src/chat-stream.ts";
import { FrameBuilder } from "../src/frames.ts";
import { serverName } from "../src/mcp.ts";
import { DateTime, type T3Projection } from "../src/t3.ts";

const OWN = serverName("chat");
const at = DateTime.makeUnsafe(1);

const call = (id: string, toolName: string, change: object = {}) => ({
  id, toolName, runId: "run", nodeId: id, type: "dynamic_tool", status: "running", input: { name: id }, title: null, parentItemId: null,
  nativeItemRef: { driver: "opencode", nativeId: `part_${id}`, strength: "strong" }, startedAt: at, completedAt: null, ...change,
});

function project(calls: ReadonlyArray<object>, asked?: string, about = "per_1") {
  const ask = { id: "row", runId: "run", nodeId: "asks", type: "approval_request", status: "waiting", requestId: "request", requestKind: "command", prompt: "*", title: asked, parentItemId: null, nativeItemRef: null, startedAt: at, completedAt: null };
  const items = asked === undefined ? calls : [...calls, ask];
  return {
    visibleTurnItems: items.map((item) => ({ item })), turnItems: items, nodes: [], providerTurns: [], messages: [], attempts: [],
    runs: [{ id: "run", status: "running", activeAttemptId: null, startedAt: at, completedAt: null, modelSelection: { model: "m" } }],
    runtimeRequests: asked === undefined ? [] : [{ id: "request", nodeId: "asks", kind: "command", status: "pending", nativeRequestRef: { nativeId: about }, responseCapability: { type: "live" }, createdAt: at, resolvedAt: null }],
    providerThreads: [{ id: "native", goal: null }], thread: { id: "chat", activeProviderThreadId: "native", modelSelection: { instanceId: "opencode", model: "m" } },
  } as unknown as T3Projection;
}

function card(calls: ReadonlyArray<object>, asked: string, about?: string) {
  const frames = new FrameBuilder().next(project(calls, asked, about)).map(({ frame }) => frame);
  const found = frames.find((frame): frame is Extract<ChatStreamFrame, { event: "pending_approval" }> => frame.event === "pending_approval");
  assert.ok(found);
  return { tool: found.data.tool, kind: found.data.kind, arguments: found.data.arguments };
}
const PLAIN = { tool: "command", kind: "command", arguments: {} };

test("a card for a Skynet tool names the one call that runs", () => {
  assert.deepEqual(card([call("a", `${OWN}_make_file`), call("b", `${OWN}_list`)], `${OWN}_make_file`), { tool: `${OWN}.make_file`, kind: "mcp_tool", arguments: { name: "a" } });
});

test("two calls of the tool, another server and another chat keep the CLI's card", () => {
  const own = `${OWN}_make_file`;
  assert.deepEqual(card([call("a", own), call("b", own)], own), PLAIN);
  assert.deepEqual(card([call("a", own, { status: "completed", completedAt: at })], own), PLAIN);
  assert.deepEqual(card([call("a", own)], `${OWN}_make`), PLAIN);
  for (const name of ["skynet-x_make_file", `${OWN}x_make_file`, `${serverName("other")}_make_file`]) assert.deepEqual(card([call("a", name)], name), PLAIN);
});

test("a call starts when its arguments are there", () => {
  const builder = new FrameBuilder();
  const starts = (input: object, status: string) => builder.next(project([call("a", `${OWN}_make_file`, { input, status })])).flatMap(({ frame }) => (frame.event === "tool_start" ? [frame.data.arguments] : []));
  assert.deepEqual(starts({}, "pending"), []);
  assert.deepEqual(starts({ name: "x" }, "running"), [{ name: "x" }]);
  assert.deepEqual(starts({ name: "x" }, "running"), []);
  assert.deepEqual(card([call("a", `${OWN}_make_file`, { input: {}, status: "pending" })], `${OWN}_make_file`), PLAIN);
});

test("a request is about the call with its complete id, also behind a prefix", () => {
  const one = call("a", "x_list", { nativeItemRef: { driver: "opencode", nativeId: "call_1", strength: "strong" } });
  const twelve = call("b", "x_make", { nativeItemRef: { driver: "opencode", nativeId: "call_12", strength: "strong" } });
  assert.deepEqual(card([one], "other", "call_12"), PLAIN);
  for (const id of ["call_12", "async:call_12", "mcp_tool_call_approval_call_12"]) {
    assert.deepEqual(card([twelve, one], "other", id).arguments, { name: "b" }, id);
  }
});

test("the calls of the chat's own server get their plain name and their object; an approval keeps the full name", () => {
  const output = [{ type: "text", text: '{"status":"queued","tab":{"kind":"setup"}}' }];
  const shown = (toolName: string, input: object = { goal: "x" }) =>
    new FrameBuilder().next(project([call("a", toolName, { input, output, status: "completed", completedAt: at })])).flatMap(({ frame }) =>
      frame.event === "tool_start" ? [frame.data.tool, frame.data.arguments, frame.data.kind] : frame.event === "tool_end" ? [frame.data.tool, frame.data.result] : [],
    );
  const own = ["start_optimization", { goal: "x" }, undefined, "start_optimization", { status: "queued", tab: { kind: "setup" } }];
  for (const name of [`mcp__${OWN}__start_optimization`, `${OWN}.start_optimization`, `${OWN}_start_optimization`]) assert.deepEqual(shown(name), own);
  assert.deepEqual(shown(`${OWN}.call_tool`, { name: "start_optimization", arguments: { goal: "x" } }), own);
  for (const name of ["mcp__skynet-x__start_optimization", `mcp__${OWN}0__start_optimization`, `${serverName("other")}.start_optimization`, "mcp__other__start_optimization"])
    assert.deepEqual(shown(name), [name, { goal: "x" }, "mcp_tool", name, JSON.stringify(JSON.parse(output[0]!.text), null, 2)]);
});

test("the start of a Skynet call has the CLI's id of the call; another call and a call with no id have none", () => {
  const started = (toolName: string, change: object = {}) =>
    new FrameBuilder().next(project([call("a", toolName, change)])).flatMap(({ frame }) => (frame.event === "tool_start" ? [frame.data.native_id] : []));
  assert.deepEqual(started(`mcp__${OWN}__list`), ["part_a"]);
  assert.deepEqual(started(`mcp__${OWN}__list`, { nativeItemRef: null }), [undefined]);
  assert.deepEqual(started("mcp__other__list"), [undefined]);
});
