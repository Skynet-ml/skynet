/** What an open chat does when T3 refuses its stream, and after it loads older turns. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import { openLocalChat, type LocalChat, type LocalChatError, type Sidecar } from "../src/index.ts";
import { createMcp } from "../src/mcp.ts";
import { Shell } from "../src/shell.ts";
import { ORCHESTRATION, id } from "../src/t3.ts";
import { createThreads } from "../src/threads.ts";
import { FAKE_ACCOUNT, startTestSidecar, watch } from "./harness.ts";

let sidecar: Sidecar;
let folder: string;

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  folder = join(started.baseDir, "project");
  mkdirSync(folder);
});
after(() => sidecar?.stop());

const connectOptions = () => ({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
const options = (chatId: string) => ({ id: chatId, folder, title: chatId, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" }) as const;

test("a stream that T3 refuses starts again when it may, and ends with an error when T3 keeps refusing", async () => {
  const connection = await T3Connection.connect(connectOptions());
  const shell = new Shell(connection);
  const context = { connection, shell };
  // T3 refuses a chat that is not there with the same tag as a failure that passes.
  const follow = (chatId: string, retry?: (error: LocalChatError) => boolean) => {
    const kinds: string[] = [];
    let refusals = 0;
    const ended = new Promise<LocalChatError>((resolve) => {
      connection.subscribe(
        ORCHESTRATION.subscribeThread,
        () => ({ threadId: id<never>(chatId) }),
        (item) => void kinds.push(item.kind),
        resolve,
        retry && ((error) => (refusals++, retry(error))),
      );
    });
    return { kinds, ended, refusals: () => refusals };
  };
  try {
    await shell.ready();
    const late = follow("late", () => true);
    const never = follow("never", () => true);
    assert.equal((await follow("never").ended).t3Tag, "OrchestrationV2GetThreadProjectionError");
    await createThreads(context, createMcp(context)).create(options("late"));
    for (let tries = 0; !late.kinds.includes("snapshot"); tries++) {
      assert.ok(tries < 200, "the refused stream came back");
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    assert.ok(late.refusals() > 0);
    assert.equal((await never.ended).code, "refused");
    assert.equal(never.refusals(), 5);
  } finally {
    shell.close();
    await connection.close();
  }
});

test("a chat that is not there gives an error at once, and older turns do not stop the live ones", async () => {
  const chat: LocalChat = await openLocalChat(connectOptions());
  try {
    const missing = watch(chat, "missing");
    const update = await missing.until(() => missing.updates.find((entry) => entry.type === "error"), "error");
    assert.equal(update.type === "error" && update.error.code, "refused");
    missing.stop();

    await chat.threads.create(options("long"));
    const first = watch(chat, "long");
    // T3 leaves turns out of the first snapshot only when the chat is long.
    for (let turn = 0; turn < 24; turn++) {
      await chat.turns.send("long", { messageId: `long-${turn}`, text: `[[say:turn ${turn}]]` });
      await first.frame("turn_end", turn);
    }
    first.stop();

    const updates: string[] = [];
    let messages = 0;
    let more = false;
    let text = "";
    let changed = () => {};
    const open = chat.stream.open("long", (entry) => {
      updates.push(entry.type);
      if (entry.type === "snapshot") [messages, more] = [entry.snapshot.messages.length, entry.snapshot.hasEarlier];
      if (entry.type === "frame" && entry.frame.event === "message_patch") text += entry.frame.data.chunk;
      changed();
    });
    const until = async (check: () => boolean) => {
      while (!check()) await new Promise<void>((resolve) => (changed = resolve));
    };
    await until(() => messages > 0);
    assert.equal(more, true);
    const before = messages;
    // The next turn runs while the older page loads.
    await Promise.all([chat.turns.send("long", { messageId: "long-live", text: "[[sleep:300]][[say:still live]]" }), open.loadEarlier()]);
    assert.ok(messages > before);
    await until(() => /still live/.test(text));
    await chat.turns.send("long", { messageId: "long-after", text: "[[say:and after]]" });
    await until(() => /and after/.test(text));
    assert.ok(!updates.includes("error"));
    open();
  } finally {
    await chat.close();
  }
});
