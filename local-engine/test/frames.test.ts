/** The frames of one turn: live output, counts, MCP calls and order. `watch` checks each frame against Skynet's schema. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { FrameBuilder } from "../src/frames.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import type { T3Projection } from "../src/t3.ts";
import { FAKE_ACCOUNT, startTestSidecar, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  folder = join(started.baseDir, "project");
  mkdirSync(folder);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const create = (id: string, toolServer?: { url: string; token: string }) =>
  chat.threads.create({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required", ...(toolServer ? { toolServer } : {}) });

test("a command shows its text in the question, its output while it runs, and the whole output at the end", async () => {
  await create("live");
  const view = watch(chat, "live");
  await chat.turns.send("live", { messageId: "live-1", text: "[[think:hm]][[stream:first|second|third]][[usage:1200/200000]]" });
  const asked = await view.frame("pending_approval");
  assert.equal(asked.kind, "command");
  assert.deepEqual(asked.arguments, { command: "stream" });
  await chat.approvals.answerApproval("live", { requestId: asked.id, decision: "accept" });
  await view.frame("turn_end");
  const ended = await view.frame("tool_end");
  assert.equal(ended.status, "ok");
  assert.match(JSON.stringify(ended.result), /first\\nsecond\\nthird/);
  const chunks = view.frames().flatMap((frame) => (frame.event === "tool_output" ? [frame.data] : []));
  assert.ok(chunks.length > 1, `output arrives in parts: ${JSON.stringify(chunks)}`);
  assert.equal(chunks.map((part) => part.chunk).join(""), "first\nsecond\nthird");
  const usage = await view.frame("context_usage");
  assert.equal(usage.used_tokens, 1200);
  assert.equal(usage.context_window, 200000);
  await view.frame("reasoning_patch");

  // A second reader gets the same turn from the stored history.
  const later = watch(chat, "live");
  await later.frame("turn_end");
  assert.equal(later.reply(), view.reply());
  view.stop();
  later.stop();
});

test("a Skynet tool call asks as an MCP tool, and its card has the plain name", async () => {
  const server = await startFakeToolServer("kind");
  try {
    await create("kind", server);
    const view = watch(chat, "kind");
    await chat.turns.send("kind", { messageId: "kind-1", text: "[[mcp:whoami]]" });
    const asked = await view.frame("pending_approval");
    assert.equal(asked.kind, "mcp_tool", JSON.stringify(view.frames()));
    await chat.approvals.answerApproval("kind", { requestId: asked.id, decision: "accept" });
    await view.frame("turn_end");
    const { tool, kind } = await view.frame("tool_start");
    assert.deepEqual([tool, kind], ["whoami", undefined]);
    view.stop();
  } finally {
    await server.stop();
  }
});

test("two messages of one turn that grow at the same time keep their own text", () => {
  const builder = new FrameBuilder();
  const step = (first: string, second: string) =>
    builder.next({
      visibleTurnItems: [["a", first], ["b", second]].map(([id, text]) => ({ item: { id, runId: "run", type: "assistant_message", status: "running", text, parentItemId: null } })),
      runs: [], runtimeRequests: [], turnItems: [], nodes: [], providerTurns: [], providerThreads: [], thread: {}, messages: [], attempts: [],
    } as unknown as T3Projection);
  let text = "";
  for (const [first, second] of [["One", ""], ["One", "Two"], ["One more", "Two"], ["One more", "Two more"], ["Edited", "Two more"]] as const) {
    for (const { frame } of step(first, second)) {
      if (frame.event === "message_patch") text = text.slice(0, text.length - (frame.data.replace ?? 0)) + frame.data.chunk;
    }
    assert.equal(text, [first, second].filter(Boolean).join("\n\n"));
  }
});

test("a to-do step gets its time from the plan, also when only the plan changes", () => {
  const builder = new FrameBuilder();
  const steps = [{ id: "1", text: "Read", status: "completed" }, { id: "2", text: "Write", status: "running" }];
  const item = { id: "todo", runId: "run", type: "todo_list", status: "running", planId: "plan", explanation: null, steps };
  const next = (planSteps: readonly object[], runStatus = "running") =>
    builder.next({
      visibleTurnItems: [{ item, visibility: "local" }],
      plans: [{ id: "plan", kind: "todo_list", steps: planSteps }],
      runs: [{ id: "run", status: runStatus }], runtimeRequests: [], turnItems: [], nodes: [], providerTurns: [], providerThreads: [], thread: {}, messages: [], attempts: [],
    } as unknown as T3Projection).flatMap(({ frame }) => (frame.event === "todo_update" ? [frame.data.steps] : []));
  const write = { step: "Write", status: "in_progress" };
  assert.deepEqual(next(steps), [[{ step: "Read", status: "completed" }, write]]);
  const timed = [{ ...steps[0], durationMs: 3400 }, steps[1]!];
  assert.deepEqual(next(timed), [[{ step: "Read", status: "completed", duration_ms: 3400 }, write]]);
  assert.deepEqual(next([...timed]), [], "the same times are not sent again");
  // A changed text is another step, so it does not take the time.
  assert.deepEqual(next([{ ...timed[0], text: "Other" }, steps[1]!]), [[{ step: "Read", status: "completed" }, write]]);
});

test("a notice about a server that needs a sign-in says how to sign in to it", () => {
  const signInOf = (item: object) => {
    const [first] = new FrameBuilder().next({
      visibleTurnItems: [{ item: { id: "n", runId: "run", threadId: "chat", providerThreadId: "pt-1", type: "system_notice", status: "completed", message: "Sign in to docs", parentItemId: null, ...item } }],
      runs: [], runtimeRequests: [], turnItems: [], nodes: [], providerTurns: [], providerThreads: [], thread: {}, messages: [], attempts: [],
    } as unknown as T3Projection);
    assert.equal(first?.frame.event, "provider_notice");
    return (first.frame.data as { mcp_sign_in?: unknown }).mcp_sign_in;
  };
  const known = { chat_id: "chat", provider_thread_id: "pt-1", server: "docs" };
  assert.deepEqual(signInOf({ mcpSignIn: { server: "docs", requested: true } }), { ...known, requested: true });
  assert.deepEqual(signInOf({ mcpSignIn: { server: "docs" } }), { ...known, requested: false });
  assert.equal(signInOf({ mcpSignIn: { server: "docs" }, providerThreadId: null }), undefined);
  assert.equal(signInOf({}), undefined);
});
