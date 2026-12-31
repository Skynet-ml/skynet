/** The chats that belong together, as the Background tasks tab shows them. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import type { ChatFamily } from "../src/types.ts";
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

async function familyWhen(chatId: string, ok: (family: ChatFamily) => boolean): Promise<ChatFamily> {
  for (let attempt = 0; ; attempt++) {
    const family = await chat.threads.family(chatId);
    if (ok(family)) return family;
    assert.ok(attempt < 60, `the family never came: ${JSON.stringify(family)}`);
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

test("a chat knows its forks, its side chats and the agent that it delegated to", async () => {
  await chat.threads.create({ id: "parent", folder, title: "Parent", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  assert.deepEqual(await chat.threads.family("parent"), { mergeBackInto: null, members: [] });

  const parent = watch(chat, "parent");
  const input = Buffer.from(JSON.stringify({ title: "Count files", task: "[[sleep:60000]]" })).toString("base64");
  await chat.turns.send("parent", { messageId: "parent-m1", text: `[[t3:delegate_task ${input}]]` });
  await chat.approvals.answerApproval("parent", { requestId: (await parent.frame("pending_approval")).id, decision: "accept" });
  await parent.frame("turn_end");

  const working = await familyWhen("parent", (family) => family.members.some((member) => member.canStop));
  const agent = working.members[0]!;
  assert.equal(working.members.length, 1);
  assert.deepEqual([agent.relation, agent.title, agent.exists, agent.wakesParent], ["delegated", "Count files", true, "always"]);
  assert.ok(agent.startedAt);
  assert.ok(agent.cardId, "the agent has its tool call in the parent");

  // From the agent's side the first chat is the parent, and there is nothing to stop or to merge.
  const back = await chat.threads.family(agent.chatId);
  assert.equal(back.mergeBackInto, null);
  assert.deepEqual(back.members.map((member) => [member.chatId, member.relation, member.canStop]), [["parent", "parent", false]]);

  await chat.turns.stopSubagent("parent", agent.subagentId!);
  const stopped = await familyWhen("parent", (family) => family.members[0]?.canStop === false);
  assert.equal(stopped.members[0]!.status, "stopped");
  assert.equal(stopped.members[0]!.exists, true, "a finished agent keeps its chat");

  assert.equal((await chat.threads.get(agent.chatId)).chat.title, "Count files");

  await chat.threads.fork({ chatId: "parent", newChatId: "fork", title: "Fork" });
  await chat.threads.fork({ chatId: "parent", newChatId: "side", title: "Side", sideChat: true });
  const all = await familyWhen("parent", (family) => family.members.length === 3);
  const seen = Object.fromEntries(all.members.map((member) => [member.title, [member.relation, member.sideChat]]));
  assert.deepEqual(seen, { "Count files": ["delegated", false], Fork: ["fork", false], Side: ["fork", true] });
  assert.equal((await chat.threads.family("fork")).mergeBackInto, "parent");
  parent.stop();

  // The chat of a finished agent also opens after a new start of the app.
  await chat.close();
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  assert.equal((await chat.threads.get(agent.chatId)).chat.title, "Count files");
});

test("a chat that is not there has no family", async () => {
  await assert.rejects(chat.threads.family("nobody"), { code: "not_found" });
});
