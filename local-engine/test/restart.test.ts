/** The same chats after the T3 server stops, crashes, or loses its connection. */
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { connect as dial, createServer, type AddressInfo, type Socket } from "node:net";
import { join } from "node:path";
import { test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { bootstrapTokenOf, openLocalChat, startSidecar, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const model = { account: FAKE_ACCOUNT, model: "default" };
const connect = (sidecar: Sidecar, httpBaseUrl = sidecar.httpBaseUrl) => openLocalChat({ httpBaseUrl, credential: sidecar.bootstrapToken });

test("a stop after a turn, and a stop during a turn: the chats continue on the same folder", async () => {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  const tools = await startFakeToolServer("r");
  let sidecar = await startSidecar(sidecarOptions(baseDir));
  let chat = await connect(sidecar);
  try {
    await chat.threads.create({ id: "done", folder, title: "Done", model, permissionMode: "approval-required", toolServer: tools });
    await chat.threads.create({ id: "busy", folder, title: "Busy", model, permissionMode: "approval-required" });
    const done = watch(chat, "done");
    await chat.turns.send("done", { messageId: "done-1", text: "[[say:first answer]]" });
    await done.frame("turn_end");
    const busy = watch(chat, "busy");
    await chat.turns.send("busy", { messageId: "busy-1", text: "[[say:half an answer]][[tool:ls]]" });
    await busy.frame("pending_approval");
    const port = Number(new URL(sidecar.httpBaseUrl).port);

    await sidecar.stop();
    sidecar = await startSidecar({ ...sidecarOptions(baseDir), port });
    // The open connection finds the new server with its old sign-in.
    await done.until(() => (done.updates.filter((update) => update.type === "connection" && update.state === "connected").length >= 1 && chat.connectionState === "connected" ? true : undefined), "reconnect");
    await busy.frame("turn_end");
    // The cut turn ended, its text stayed, and its question is gone.
    assert.equal(busy.reply(), "half an answer");
    assert.equal(busy.frames().some((frame) => frame.event === "pending_approval" || frame.event === "done"), false);
    const status = (await chat.threads.list()).find((entry) => entry.id === "busy");
    assert.deepEqual([status?.status, status?.needsAnswer], ["idle", false]);

    await chat.turns.send("busy", { messageId: "busy-2", text: "[[say:second try]]" });
    await busy.frame("turn_end", 1);
    await chat.turns.send("done", { messageId: "done-2", text: "[[servers]][[mcp:whoami]]" });
    const asked = await done.frame("pending_approval");
    await chat.approvals.answerApproval("done", { requestId: asked.id, decision: "accept" });
    await done.frame("turn_end", 1);
    assert.match(done.reply(), /owner=r/);
    await chat.close();

    // A new connection reads the same history.
    chat = await connect(sidecar);
    const again = watch(chat, "done");
    const first = await again.until(() => again.updates.find((update) => update.type === "snapshot"), "snapshot");
    assert.ok(first.type === "snapshot");
    assert.deepEqual(first.snapshot.messages.map((message) => message.role), ["user", "assistant", "user", "assistant"]);
  } finally {
    await chat.close();
    await sidecar.stop();
    await tools.stop();
  }
});

test("a crash during a turn: the turn ends and the chat continues", async () => {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  let sidecar = await startSidecar(sidecarOptions(baseDir));
  const chat = await connect(sidecar);
  try {
    await chat.threads.create({ id: "crash", folder, title: "Crash", model, permissionMode: "approval-required" });
    const view = watch(chat, "crash");
    await chat.turns.send("crash", { messageId: "crash-1", text: "[[say:before the crash]][[sleep:60000]]" });
    await view.until(() => (view.reply() === "before the crash" ? true : undefined), "text");
    const { port } = sidecar;
    process.kill(sidecar.pid, "SIGKILL");
    assert.equal((await sidecar.exited).signal, "SIGKILL");
    await assert.rejects(chat.turns.stop("crash"), { code: "disconnected" });

    sidecar = await startSidecar({ ...sidecarOptions(baseDir), port });
    await view.frame("turn_end");
    assert.match(view.reply(), /^before the c/);
    await chat.turns.send("crash", { messageId: "crash-2", text: "[[say:after]]" });
    // T3 itself tells the CLI to continue the cut turn, so that turn can end before ours.
    await view.until(() => (view.reply().endsWith("after") ? true : undefined), "the new answer");
    await view.frame("turn_end", 2);
    assert.match(view.reply(), /^before the crash[^]*Continue where you left off/);
  } finally {
    await chat.close();
    await sidecar.stop();
  }
});

test("a lost connection during a turn: the turn goes on, and no text is lost or doubled", async () => {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  const sidecar = await startSidecar(sidecarOptions(baseDir));
  const sockets = new Set<Socket>();
  let open = true;
  const proxy = createServer((client) => {
    if (!open) return void client.destroy();
    const server = dial(sidecar.port, "127.0.0.1");
    for (const [from, to] of [[client, server], [server, client]] as const) {
      sockets.add(from);
      from.on("error", () => {}).on("close", () => (sockets.delete(from), to.destroy())).pipe(to);
    }
  });
  await new Promise<void>((resolve) => proxy.listen(0, "127.0.0.1", resolve));
  const chat = await connect(sidecar, `http://127.0.0.1:${(proxy.address() as AddressInfo).port}`);
  try {
    await chat.threads.create({ id: "drop", folder, title: "Drop", model, permissionMode: "approval-required" });
    const view = watch(chat, "drop");
    // T3 shows a running answer in whole paragraphs.
    const text = Array.from({ length: 30 }, (_, index) => `Paragraph ${index} has a few words.`).join("\n\n");
    await chat.turns.send("drop", { messageId: "drop-1", text: `[[say:${text}]]` });
    await view.until(() => (view.reply().includes("Paragraph 3") ? true : undefined), "first text");
    open = false;
    for (const socket of [...sockets]) socket.destroy();
    await view.until(() => (chat.connectionState === "connecting" ? true : undefined), "the loss");
    assert.equal(view.reply().includes("Paragraph 29"), false);
    await new Promise((resolve) => setTimeout(resolve, 600));
    open = true;
    await view.frame("turn_end");
    assert.equal(view.reply(), text);
    assert.equal(view.frames().filter((frame) => frame.event === "turn_end").length, 1);
    assert.deepEqual(view.updates.filter((update) => update.type === "error"), []);
  } finally {
    await chat.close();
    proxy.close();
    await sidecar.stop();
  }
});

test("an engine that forgot the session: the same chat connection signs in again", async () => {
  // T3 also forgets the session when it is 30 days old.
  const bootstrapSecret = "s".repeat(64);
  let sidecar = await startSidecar({ ...sidecarOptions(makeBaseDir()), bootstrapSecret });
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: () => bootstrapTokenOf(bootstrapSecret) });
  try {
    const { port } = sidecar;
    const seen: string[] = [];
    chat.onConnectionState((state) => seen.push(state));
    await sidecar.stop();
    sidecar = await startSidecar({ ...sidecarOptions(makeBaseDir()), port, bootstrapSecret });
    const deadline = Date.now() + 40_000;
    while (chat.connectionState !== "connected" && chat.connectionState !== "closed" && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(chat.connectionState, "connected", seen.join());
    assert.deepEqual(await chat.threads.list(), []);
  } finally {
    await chat.close();
    await sidecar.stop();
  }
});

test("a log that grew over its limit moves away at the next start", async () => {
  const baseDir = makeBaseDir();
  const log = join(baseDir, "sidecar.log");
  const entry = join(baseDir, "exit.mjs");
  writeFileSync(entry, 'console.log("new line"); process.exit(76);');
  writeFileSync(log, "x".repeat(10 * 1024 * 1024 + 1));
  await assert.rejects(startSidecar({ ...sidecarOptions(baseDir), entry }), { code: 76 });
  assert.equal(statSync(`${log}.old`).size, 10 * 1024 * 1024 + 1);
  assert.match(readFileSync(log, "utf8"), /^new line/);
});
