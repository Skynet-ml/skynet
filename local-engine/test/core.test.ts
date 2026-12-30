/** One chat from start to end through the public interface, with the fake CLI and a fake tool server. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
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

const model = { account: FAKE_ACCOUNT, model: "default" };

test("create refuses a missing permission mode", async () => {
  await assert.rejects(chat.threads.create({ id: "x", folder, title: "x", model } as never), { code: "invalid" });
});

test("send, stream text, approve a command and a Skynet tool", async () => {
  const tools = await startFakeToolServer("one");
  try {
    await chat.threads.create({ id: "one", folder, title: "One", model, permissionMode: "approval-required", toolServer: tools });
    const view = watch(chat, "one");
    await view.until(() => view.updates.find((update) => update.type === "snapshot"), "snapshot");
    await chat.turns.send("one", { messageId: "one-1", text: "[[say:Hello from the fake agent]][[tool:ls]][[mcp:whoami]]" });
    for (let index = 0; index < 2; index++) {
      const asked = await view.until(() => view.frames().filter((frame) => frame.event === "pending_approval")[index], "approval");
      assert.equal(asked.event, "pending_approval");
      if (asked.event === "pending_approval") await chat.approvals.answerApproval("one", { requestId: asked.data.id, decision: "accept" });
    }
    await view.until(() => view.frames().find((frame) => frame.event === "turn_end"), "turn end");
    const live = view.frames().flatMap((frame) => (frame.event === "message_patch" ? [frame.data] : []))
      .reduce((text, patch) => text.slice(0, text.length - (patch.replace ?? 0)) + patch.chunk, "");
    assert.match(live, /Hello from the fake agent/);
    assert.match(live, /ls: ran ls/);
    assert.match(live, /owner=one/);
    assert.deepEqual(tools.calls, ["whoami"]);
    assert.equal(view.frames().filter((frame) => frame.event === "approval_resolved").length, 2);
    assert.equal(view.frames().filter((frame) => frame.event === "turn_end").length, 1);
    if (process.env["DUMP"]) for (const frame of view.frames()) console.log(JSON.stringify(frame));
    view.stop();

    const again = watch(chat, "one");
    const first = await again.until(() => again.updates.find((update) => update.type === "snapshot"), "second snapshot");
    assert.ok(first.type === "snapshot");
    assert.deepEqual(first.snapshot.messages.map((message) => message.role), ["user", "assistant"]);
    again.stop();
  } finally {
    await tools.stop();
  }
});

test("stop ends a running turn", async () => {
  await chat.threads.create({ id: "two", folder, title: "Two", model, permissionMode: "approval-required" });
  const view = watch(chat, "two");
  await chat.turns.send("two", { messageId: "two-1", text: "[[servers]][[say:working]][[sleep:60000]]" });
  await view.until(() => view.frames().find((frame) => frame.event === "message_patch" && /working|g/.test(frame.data.chunk)), "text");
  await chat.turns.stop("two");
  await view.until(() => view.frames().find((frame) => frame.event === "turn_end"), "turn end");
  const text = JSON.stringify(view.frames());
  assert.match(text, /servers=/);
  assert.doesNotMatch(text, /skynet-/, "chat two must not get chat one's server");
  view.stop();
});
