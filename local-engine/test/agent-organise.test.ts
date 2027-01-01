/** The tools with which an agent organises chats, and the question of a delegated agent that wakes its parent chat. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, startTestSidecar, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
const use = (tool: string, input: object) => `[[t3:${tool} ${Buffer.from(JSON.stringify(input)).toString("base64")}]]`;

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

const open = (id: string) =>
  chat.threads.create({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
type Chat = Awaited<ReturnType<LocalChat["threads"]["list"]>>[number];
async function chatWhen(id: string, ok: (chat: Chat) => boolean): Promise<Chat> {
  for (let tries = 0; ; tries++) {
    const found = (await chat.threads.list()).find((one) => one.id === id);
    if (found && ok(found)) return found;
    assert.ok(tries < 100, `never came: ${JSON.stringify(found)}`);
    await sleep(100);
  }
}

test("an agent ends, snoozes and groups another chat, and the list shows it", async () => {
  await open("agent");
  await open("other");
  const until = new Date(Date.now() + 3_600_000).toISOString();
  const agent = watch(chat, "agent");
  let turns = 0;
  const run = async (text: string) => {
    await chat.turns.send("agent", { messageId: `m${turns}`, text });
    await agent.frame("turn_end", turns++);
  };
  await run(use("t3_thread_organize", { threadId: "other", action: "snooze", snoozedUntil: until }));
  assert.equal((await chatWhen("other", ({ wakesAt }) => wakesAt !== null)).wakesAt, until);
  await run(use("t3_thread_organize", { threadId: "other", action: "unsnooze" }) + use("t3_thread_organize", { threadId: "other", action: "settle" }));
  assert.equal((await chatWhen("other", ({ done }) => done)).wakesAt, null);
  // T3 gives agents its group tool when groups are on: Skynet turns them on with the user's first group.
  const group = use("t3_thread_group", { threadId: "other", action: "group", group: { id: crypto.randomUUID(), name: "Launch" } });
  await chat.organise.setGroup("agent", "Mine");
  await run(group);
  assert.equal((await chatWhen("other", (one) => one.group !== null)).group, "Launch");
  agent.stop();
});

test("the question of a delegated agent wakes the parent chat", async () => {
  await open("parent");
  const parent = watch(chat, "parent");
  await chat.turns.send("parent", { messageId: "p1", text: use("delegate_task", { title: "Pick a color", task: "[[ask]]" }) });
  await parent.frame("turn_end");
  // Nobody writes in the parent chat: the second turn is the wake-up.
  await parent.frame("turn_end", 1);
  const child = (await chat.threads.family("parent")).members[0]!;
  assert.equal((await chatWhen(child.chatId, ({ needsAnswer }) => needsAnswer)).id, child.chatId);
  assert.match(parent.reply(), /is blocked on a question/);
  parent.stop();
});
