/** Side chats and the MCP switches of a chat and a folder, against the real T3 server with a fake CLI. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;

before(async () => {
  const baseDir = makeBaseDir();
  sidecar = await startSidecar(sidecarOptions(baseDir));
  folder = join(baseDir, "project");
  mkdirSync(folder);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const create = (id: string, extra = {}) =>
  chat.threads.create({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access", ...extra });
const find = async (id: string) => (await chat.threads.list()).find((entry) => entry.id === id);

async function ask(chatId: string, text: string): Promise<string> {
  const seen = watch(chat, chatId);
  try {
    await seen.until(() => (seen.updates.some((update) => update.type === "snapshot") ? true : undefined), "snapshot");
    const before = seen.frames().filter((frame) => frame.event === "done").length;
    await chat.turns.send(chatId, { messageId: crypto.randomUUID(), text });
    await seen.frame("done", before);
    return seen.reply();
  } finally {
    seen.stop();
  }
}

test("a side chat knows its chat, answers beside it, and gives its answer back", async () => {
  await create("main");
  await ask("main", "[[say:the main answer]]");
  const side = await chat.threads.fork({ chatId: "main", newChatId: "side", sideChat: true });
  assert.deepEqual([side.parentId, side.sideChat, side.started], ["main", true, false]);
  assert.equal((await find("main"))?.sideChat, false);
  await assert.rejects(chat.threads.mergeBack("side"), { code: "refused" }, "nothing to give yet");
  await assert.rejects(chat.threads.mergeBack("main"), { code: "invalid" });
  await assert.rejects(chat.threads.fork({ chatId: "side", newChatId: "side-side", sideChat: true }), { code: "refused" });

  assert.match(await ask("side", "[[say:the side answer]]"), /the side answer/);
  assert.equal((await find("side"))?.started, true);
  assert.equal((await chat.threads.get("side")).messages.length, 2, "it shows only its own messages");
  assert.equal((await chat.threads.get("main")).messages.length, 2, "the main chat did not change");
  await chat.threads.mergeBack("side");
  assert.equal((await chat.threads.get("main")).messages.length, 2, "the answer waits for the next message");
  await ask("main", "[[say:ok]]");
});

test("a fork gives its answer back to the chat it came from", async () => {
  await create("source");
  await ask("source", "[[say:the first answer]]");
  await chat.threads.fork({ chatId: "source", newChatId: "forked" });
  await ask("forked", "[[say:the forked answer]]");
  assert.equal((await chat.threads.family("forked")).mergeBackInto, "source");
  await chat.threads.mergeBack("forked");
  assert.equal((await chat.threads.get("source")).messages.length, 2, "the answer waits for the next message");
  await ask("source", "[[say:ok]]");
  assert.ok(await find("forked"), "the fork stays");
  await assert.rejects(chat.threads.mergeBack("source"), { code: "invalid" });
});

test("the modes of a chat are also the modes of its side chats", async () => {
  await create("modes");
  await ask("modes", "[[say:hi]]");
  await chat.threads.fork({ chatId: "modes", newChatId: "modes-side", sideChat: true });
  await chat.threads.fork({ chatId: "modes", newChatId: "modes-fork" });
  await chat.turns.setPermissionMode("modes", "approval-required");
  // T3 answers a command a moment before its list has the change.
  for (let tries = 0; tries < 100 && (await find("modes-side"))?.permissionMode !== "approval-required"; tries += 1) await new Promise((done) => setTimeout(done, 20));
  const list = await chat.threads.list();
  const mode = (id: string) => list.find((entry) => entry.id === id)?.permissionMode;
  assert.deepEqual([mode("modes"), mode("modes-side"), mode("modes-fork")], ["approval-required", "approval-required", "full-access"]);
});

test("an unused side chat goes away, a used one goes with its chat", async () => {
  const own = await startFakeToolServer("side");
  try {
    await create("parent", { toolServer: own });
    await ask("parent", "[[say:hi]]");
    await chat.threads.fork({ chatId: "parent", newChatId: "unused", sideChat: true, toolServer: own });
    await chat.threads.fork({ chatId: "parent", newChatId: "used", sideChat: true, toolServer: own });
    await ask("used", "[[say:hello]]");
    await assert.rejects(chat.threads.dropUnused("parent"), { code: "invalid" });
    await chat.threads.dropUnused("unused");
    await chat.threads.dropUnused("used");
    assert.deepEqual([await find("unused"), (await find("used"))?.id], [undefined, "used"]);
    await chat.threads.delete("parent");
    assert.equal(await find("used"), undefined);
  } finally {
    await own.stop();
  }
});

test("the switches of a chat and a folder are kept, and never show Skynet's own server", async () => {
  const own = await startFakeToolServer("scope");
  try {
    assert.deepEqual(await chat.mcpScope.get({ folder }), { chat: {}, folder: {} });
    await create("scope", { toolServer: own });
    assert.deepEqual(await chat.mcpScope.get({ chatId: "scope", folder }), { chat: {}, folder: {} });
    await chat.mcpScope.setChat("scope", { docs: false, search: true });
    await chat.mcpScope.setFolder(folder, { docs: true, search: false });
    assert.deepEqual(await chat.mcpScope.get({ chatId: "scope", folder: `${folder}/` }), {
      chat: { docs: false, search: true },
      folder: { docs: true, search: false },
    });
    assert.match(await ask("scope", "[[servers]][[mcp:whoami]]"), /owner=scope/, "the chat keeps Skynet's own tools");
    await chat.mcpScope.setChat("scope", {});
    await chat.mcpScope.setFolder(folder, { docs: false });
    assert.deepEqual(await chat.mcpScope.get({ chatId: "scope", folder }), { chat: {}, folder: { docs: false } });
    await assert.rejects(chat.mcpScope.setChat("scope", { "skynet-1": false }), { code: "invalid" });
    await assert.rejects(chat.mcpScope.setFolder(folder, { "Bad Name": false }), { code: "invalid" });
  } finally {
    await own.stop();
  }
});
