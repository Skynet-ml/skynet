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

test("a Skynet tool call has the kind mcp_tool", async () => {
  const server = await startFakeToolServer("kind");
  try {
    await create("kind", server);
    const view = watch(chat, "kind");
    await chat.turns.send("kind", { messageId: "kind-1", text: "[[mcp:whoami]]" });
    const asked = await view.frame("pending_approval");
    assert.equal(asked.kind, "mcp_tool", JSON.stringify(view.frames()));
    await chat.approvals.answerApproval("kind", { requestId: asked.id, decision: "accept" });
    await view.frame("turn_end");
    assert.equal((await view.frame("tool_start")).kind, "mcp_tool");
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
