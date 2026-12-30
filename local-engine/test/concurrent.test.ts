/** Two chats at once, each with its own Skynet tool server, with answers that cross in time. */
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

test("two chats in one folder wait at the same time, and each tool call reaches only its own server", async () => {
  const servers = { a: await startFakeToolServer("a"), b: await startFakeToolServer("b") };
  try {
    const model = { account: FAKE_ACCOUNT, model: "default" };
    for (const id of ["a", "b"] as const) {
      await chat.threads.create({ id, folder, title: id, model, permissionMode: "approval-required", toolServer: servers[id] });
    }
    const a = watch(chat, "a");
    const b = watch(chat, "b");
    await Promise.all([
      chat.turns.send("a", { messageId: "a-m1", text: "[[servers]][[mcp:whoami]][[mcp:whoami]]" }),
      chat.turns.send("b", { messageId: "b-m1", text: "[[servers]][[mcp:whoami]]" }),
    ]);

    // Both wait, and nothing has run.
    const [a1, b1] = await Promise.all([a.frame("pending_approval"), b.frame("pending_approval")]);
    assert.notEqual(a1.id, b1.id);
    assert.deepEqual([servers.a.calls, servers.b.calls], [[], []]);

    // The chat that started last gets the first answer. The other one keeps waiting.
    await chat.approvals.answerApproval("b", { requestId: b1.id, decision: "accept" });
    await b.frame("turn_end");
    assert.deepEqual([servers.a.calls, servers.b.calls], [[], ["whoami"]]);
    assert.equal(a.frames().some((frame) => frame.event === "approval_resolved"), false);

    // One yes, then one no while chat B works again.
    await chat.approvals.answerApproval("a", { requestId: a1.id, decision: "accept" });
    const a2 = await a.frame("pending_approval", 1);
    await chat.turns.send("b", { messageId: "b-m2", text: "[[mcp:whoami]]" });
    const b2 = await b.frame("pending_approval", 1);
    await chat.approvals.answerApproval("a", { requestId: a2.id, decision: "decline" });
    await a.frame("turn_end");
    await chat.approvals.answerApproval("b", { requestId: b2.id, decision: "accept" });
    await b.frame("turn_end", 1);

    assert.deepEqual([servers.a.calls, servers.b.calls], [["whoami"], ["whoami", "whoami"]]);
    assert.deepEqual([servers.a.refused(), servers.b.refused()], [0, 0]);
    assert.match(a.reply(), /owner=a/);
    assert.match(a.reply(), /not allowed/);
    assert.doesNotMatch(a.reply(), /owner=b/);
    assert.match(b.reply(), /owner=b/);
    assert.doesNotMatch(b.reply(), /owner=a|not allowed/);
    // Each session got exactly one Skynet server, its own.
    const names = [a, b].map((view) => view.reply().match(/skynet-[0-9a-f]+/g));
    assert.deepEqual(names, [[chat.mcp.serverName("a")], [chat.mcp.serverName("b")]]);
    a.stop();
    b.stop();
  } finally {
    await servers.a.stop();
    await servers.b.stop();
  }
});
