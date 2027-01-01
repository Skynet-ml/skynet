/** A chat that an agent starts with T3's own tools, and the Skynet tools it gets from its parent. */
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

test("a chat that an agent starts has the parent's tools in its first turn only, and asks before it uses them", async () => {
  const server = await startFakeToolServer("parent");
  try {
    await chat.threads.create({
      id: "parent", folder, title: "parent", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required", toolServer: server,
    });
    const parent = watch(chat, "parent");
    const input = Buffer.from(JSON.stringify({ threads: [{ title: "child", prompt: "[[servers]][[mcp:whoami]]" }] })).toString("base64");
    await chat.turns.send("parent", { messageId: "parent-m1", text: `[[t3:create_threads ${input}]]` });
    await chat.approvals.answerApproval("parent", { requestId: (await parent.frame("pending_approval")).id, decision: "accept" });
    await parent.frame("turn_end");

    const childId = await new Promise<string>((resolve, reject) => {
      const stop = chat.threads.watch((chats) => {
        const child = chats.find((entry) => entry.title === "child");
        if (child) resolve(child.id), queueMicrotask(() => stop());
      }, reject);
    });
    const child = watch(chat, childId);
    const request = await child.frame("pending_approval");
    // T3 gives the parent's tools to the child. Only the question to the user stands before the call.
    assert.deepEqual(server.calls, []);
    await chat.approvals.answerApproval(childId, { requestId: request.id, decision: "accept" });
    await child.frame("turn_end");
    assert.deepEqual(server.calls, ["whoami"]);
    assert.match(child.reply(), new RegExp(chat.mcp.serverName("parent")));

    // After that turn the adapter takes them away (a moment later), and the parent keeps its own.
    const lastServers = () => child.reply().split("servers=").at(-1)!;
    for (let turn = 1; /skynet-/.test(lastServers()); turn++) {
      assert.ok(turn < 10, "the child still has the parent's tools");
      // T3 takes the change only between two turns, so the user must pause for a moment.
      await new Promise((resolve) => setTimeout(resolve, 500));
      await chat.turns.send(childId, { messageId: `child-again-${turn}`, text: "[[servers]]" });
      await child.frame("turn_end", turn);
    }
    assert.match(lastServers(), /t3-code/);
    await chat.turns.send("parent", { messageId: "parent-m2", text: "[[servers]]" });
    await parent.frame("turn_end", 1);
    assert.match(parent.reply().split("servers=")[1]!, new RegExp(chat.mcp.serverName("parent")));
    parent.stop();
    child.stop();
  } finally {
    await server.stop();
  }
});
