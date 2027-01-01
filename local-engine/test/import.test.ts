/** Old CLI sessions. All session files are fakes in the HOME of the test; no CLI exists there. */
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { createImport } from "../src/import.ts";
import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { createMcp } from "../src/mcp.ts";
import { PendingImports } from "../src/pending-imports.ts";
import { Shell } from "../src/shell.ts";
import { createStream } from "../src/stream.ts";
import { createThreads } from "../src/threads.ts";
import { createTurns } from "../src/turns.ts";
import { FAKE_ACCOUNT, adapterDir, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const CLAUDE_ID = "11111111-2222-4333-8444-555555555555";
const CODEX_ID = "019a0000-1111-7222-8333-444444444444";
let sidecar: Sidecar;
let chat: Opened;
let folder: string;
let claudeFile: string;
let home: string;
let stateFile: string;

type Opened = LocalChat & { readonly connection: T3Connection };

/** The parts of `openLocalChat` that an import needs, with the state file. `onModeChange` runs before each mode change. */
async function open(onModeChange?: (connection: T3Connection) => Promise<void>): Promise<Opened> {
  const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  const command = connection.command.bind(connection);
  connection.command = async (input) => {
    if (input.type === "thread.runtime-mode.set" && onModeChange) await onModeChange(connection);
    return command(input);
  };
  const shell = new Shell(connection);
  const context: Context = { connection, shell };
  const mcp = createMcp(context);
  const pending = new PendingImports(context, stateFile);
  const parts = {
    connection,
    threads: createThreads(context, mcp, pending),
    stream: createStream(context),
    turns: pending.guard(createTurns(context)),
    import: createImport(context, pending),
    async close() {
      pending.close();
      shell.close();
      await connection.close();
    },
  };
  return parts as unknown as Opened;
}

const codexSession = (sessionId: string, cwd: string) => {
  const dir = join(home, ".codex/sessions/2026/12/01");
  mkdirSync(dir, { recursive: true });
  const recent = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
  writeFileSync(join(dir, `rollout-2026-12-01T10-00-00-${sessionId}.jsonl`), lines([
    { type: "session_meta", timestamp: recent(10), payload: { id: sessionId, cwd, timestamp: recent(10) } },
    { type: "response_item", timestamp: recent(9), payload: { type: "message", role: "user", content: [{ type: "input_text", text: "old codex question" }] } },
    { type: "response_item", timestamp: recent(8), payload: { type: "message", role: "assistant", content: [{ type: "output_text", text: "old codex answer" }] } },
  ]));
};

/** Every WebSocket that the adapter opened, so a test can cut them. */
const sockets = new Set<WebSocket>();
globalThis.WebSocket = class extends WebSocket {
  constructor(...args: ConstructorParameters<typeof WebSocket>) {
    super(...args);
    sockets.add(this);
  }
};

const lines = (records: ReadonlyArray<object>) => records.map((record) => `${JSON.stringify(record)}\n`).join("");

before(async () => {
  const baseDir = realpathSync(makeBaseDir());
  const options = sidecarOptions(baseDir);
  home = join(baseDir, "home");
  stateFile = join(baseDir, "skynet-imports.json");
  // T3 never offers a folder inside its own data folder.
  folder = join(realpathSync(makeBaseDir()), "old-project");
  mkdirSync(folder);
  const recent = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

  const claudeDir = join(home, ".claude/projects", folder.replaceAll(/[^a-zA-Z0-9]/g, "-"));
  mkdirSync(claudeDir, { recursive: true });
  claudeFile = join(claudeDir, `${CLAUDE_ID}.jsonl`);
  const claude = { cwd: folder, sessionId: CLAUDE_ID, version: "2.0.0", isSidechain: false, userType: "external" };
  writeFileSync(claudeFile, lines([
    { ...claude, type: "user", uuid: "u1", parentUuid: null, timestamp: recent(20), message: { role: "user", content: "old claude question" } },
    { ...claude, type: "assistant", uuid: "a1", parentUuid: "u1", timestamp: recent(19), message: { id: "m1", role: "assistant", model: "claude-test", content: [{ type: "text", text: "old claude answer" }] } },
  ]));

  codexSession(CODEX_ID, folder);

  const node = options.nodePath!;
  const missing = join(baseDir, "no-such-cli");
  sidecar = await startSidecar({
    ...options,
    initialSettings: {
      providerInstances: {
        claudeAgent: { driver: "claudeAgent", enabled: true, config: { binaryPath: missing } },
        codex: { driver: "codex", enabled: true, config: { binaryPath: missing } },
        [FAKE_ACCOUNT]: { driver: "acpRegistry", enabled: true, config: { source: "local", commandPath: node, commandArgs: [join(adapterDir, "fake/import-acp-agent.ts"), folder] } },
      },
    },
  });
  chat = await open();
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const talk = async (chatId: string) => (await chat.threads.get(chatId)).messages.map(({ role, text }) => [role, text]);

test("scan finds Claude and Codex sessions by folder, and import makes chats that ask first", async () => {
  const original = readFileSync(claudeFile, "utf8");
  const entry = (await chat.import.scan()).find((candidate) => candidate.folder === folder);
  assert.ok(entry, "the folder is in the scan");
  assert.equal(entry.chats, 2);
  assert.equal(entry.git, false, "the folder is no git repository");
  assert.equal(entry.known, false, "the engine has no project for the folder yet");
  assert.deepEqual(entry.driver.split(", ").sort(), ["claudeAgent", "codex"]);

  const results = await chat.import.import([entry.id, "folder:/never/scanned"]);
  assert.match(results.at(-1)!.error!, /Scan again/);
  const chatIds = results.slice(0, -1).map((result) => result.chatId!);
  assert.deepEqual([...chatIds].sort(), [`import:claudeAgent:${CLAUDE_ID}`, `import:codex:${CODEX_ID}`]);
  for (const listed of (await chat.threads.list()).filter(({ id }) => chatIds.includes(id))) {
    assert.deepEqual([listed.permissionMode, listed.folder], ["approval-required", folder]);
  }
  assert.deepEqual(await talk(`import:claudeAgent:${CLAUDE_ID}`), [["user", "old claude question"], ["assistant", "old claude answer"]]);
  assert.deepEqual(await talk(`import:codex:${CODEX_ID}`), [["user", "old codex question"], ["assistant", "old codex answer"]]);

  const again = await chat.import.import([entry.id]);
  assert.deepEqual(again.map((result) => result.chatId), [null], "no double chats");
  assert.equal((await chat.import.scan()).find((candidate) => candidate.folder === folder)?.known, true, "now the engine has a project for it");
  assert.equal(readFileSync(claudeFile, "utf8"), original, "the CLI's file did not change");
});

test("scan lists the stored sessions of an ACP agent, and an imported one continues", async () => {
  const acpEntries = async () => (await chat.import.scan()).filter((entry) => entry.id.startsWith(`${FAKE_ACCOUNT}:`));
  let entries = await acpEntries();
  // T3 knows that the agent has a session list only after its first check of the agent.
  for (let tries = 0; entries.length === 0 && tries < 50; tries++) {
    await new Promise((resolve) => setTimeout(resolve, 200));
    entries = await acpEntries();
  }
  assert.deepEqual(entries.map((entry) => entry.title).sort(), ["First old session", "Second old session"]);
  const one = { folder, account: FAKE_ACCOUNT };
  assert.deepEqual((await chat.import.scan(one)).map((entry) => entry.title).sort(), ["First old session", "Second old session"], "one account and folder");
  await assert.rejects(chat.import.scan({ folder, account: "claudeAgent" }), { code: "unsupported" });
  const [result] = await chat.import.import([`${FAKE_ACCOUNT}:old-1`]);
  assert.equal(result?.error, null);
  const chatId = result!.chatId!;
  assert.equal((await chat.threads.get(chatId)).chat.permissionMode, "approval-required");
  const view = watch(chat, chatId);
  await view.until(() => (view.updates.length > 0 ? true : undefined), "snapshot");
  assert.deepEqual(await talk(chatId), [["user", "question of old-1"], ["assistant", "answer of old-1"]]);
  await chat.turns.send(chatId, { messageId: "next", text: "go on" });
  await view.frame("turn_end");
  view.stop();
  assert.match((await talk(chatId)).at(-1)![1]!, /continued old-1/);
  assert.deepEqual((await acpEntries()).map((entry) => entry.title), ["Second old session"]);
  assert.deepEqual((await chat.import.scan(one)).map((entry) => entry.title), ["Second old session"]);
  const used = await chat.import.used(folder);
  assert.deepEqual([...used].sort(), [CLAUDE_ID, CODEX_ID, "old-1"].sort(), "the sessions of the imported chats");
  assert.deepEqual(await chat.import.used("/no/such/project"), []);
});

test("a stored session that no chat uses can be deleted, one time", async () => {
  const entry = async (sessionId: string) => (await chat.import.scan({ folder, account: FAKE_ACCOUNT })).find(({ id }) => id === `${FAKE_ACCOUNT}:${sessionId}`);
  assert.equal((await entry("old-2"))?.canDelete, true);
  await assert.rejects(chat.import.delete(`${FAKE_ACCOUNT}:old-1`), { code: "not_found" }, "a chat uses it");
  await assert.rejects(chat.import.delete(`folder:${folder}`), { code: "not_found" });
  await chat.import.delete(`${FAKE_ACCOUNT}:old-2`);
  // T3 also deletes the sessions of its own checks.
  assert.deepEqual(readFileSync(`${folder}.deleted`, "utf8").split("\n").filter((id) => id.startsWith("old-")), ["old-2"]);
  assert.equal(await entry("old-2"), undefined);
  await assert.rejects(chat.import.delete(`${FAKE_ACCOUNT}:old-2`), { code: "not_found" });
});

const modeOf = async (chatId: string) => (await chat.threads.list()).find((entry) => entry.id === chatId)?.permissionMode;
const until = async (test: () => Promise<boolean>, what: string) => {
  for (let tries = 0; !(await test()); tries++) {
    assert.ok(tries < 100, what);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
};

test("the adapter stops between the import and the mode change: the next start closes the gap before any turn", async () => {
  const other = join(realpathSync(makeBaseDir()), "cut-project");
  mkdirSync(other);
  const [first, second] = ["019a0000-1111-7222-8333-555555555555", "019a0000-1111-7222-8333-666666666666"];
  const cut = async () => {
    await chat.close();
    // The connection ends at the first mode change, so T3 never gets one.
    chat = await open((connection) => connection.close());
    const entry = (await chat.import.scan()).find((candidate) => candidate.folder === other)!;
    const [result] = await chat.import.import([entry.id]);
    assert.ok(result?.error, "the import reports the failure");
    await chat.close();
  };

  codexSession(first, other);
  await cut();
  const firstChat = `import:codex:${first}`;
  const release = Promise.withResolvers<void>();
  chat = await open(() => release.promise);
  assert.equal(await modeOf(firstChat), "full-access", "this is the gap");
  await assert.rejects(chat.turns.send(firstChat, { messageId: "early", text: "no" }), { code: "refused", message: /not confirmed/ });
  await assert.rejects(chat.turns.resumeQueue(firstChat), { code: "refused" });
  await assert.rejects(chat.turns.resume(firstChat), { code: "refused", message: /not confirmed/ });
  await assert.rejects(chat.turns.retrySetup(firstChat, "turn"), { code: "refused", message: /not confirmed/ });
  await assert.rejects(chat.turns.setPermissionMode(firstChat, "full-access"), { code: "refused" });
  await assert.rejects(chat.threads.fork({ chatId: firstChat, newChatId: "early-fork" }), { code: "refused" });
  release.resolve();
  await until(async () => (await modeOf(firstChat)) === "approval-required", "the mode changes without a call");
  // The CLI does not exist here, so this proves only that T3 takes the message now.
  await chat.turns.send(firstChat, { messageId: "later", text: "yes" });

  // The user now chooses full access. A second import that also stops must not undo that.
  await chat.turns.setPermissionMode(firstChat, "full-access");
  await until(async () => (await modeOf(firstChat)) === "full-access", "the user's choice");
  codexSession(second, other);
  await cut();
  chat = await open();
  await until(async () => (await modeOf(`import:codex:${second}`)) === "approval-required", "the new chat is safe");
  assert.equal(await modeOf(firstChat), "full-access");
});

test("the import guard runs before a move and before the account switch of a send", async (t) => {
  const other = join(realpathSync(makeBaseDir()), "guard-project");
  mkdirSync(other);
  const session = "019a0000-1111-7222-8333-888888888888";
  codexSession(session, other);
  await chat.close();
  chat = await open((connection) => connection.close());
  const entry = (await chat.import.scan()).find((candidate) => candidate.folder === other)!;
  await chat.import.import([entry.id]);
  await chat.close();

  const release = Promise.withResolvers<void>();
  const { command, call } = T3Connection.prototype;
  const calls: string[] = [];
  t.mock.method(T3Connection.prototype, "command", async function (this: T3Connection, input: Parameters<typeof command>[0]) {
    if (input.type === "thread.runtime-mode.set") await release.promise;
    calls.push(input.type);
    return command.call(this, input);
  });
  t.mock.method(T3Connection.prototype, "call", function (this: T3Connection, ...input: Parameters<typeof call>) {
    calls.push(input[0]);
    return call.apply(this, input);
  });
  const whole = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile });
  const chatId = `import:codex:${session}`;
  try {
    await whole.threads.list();
    calls.length = 0;
    await assert.rejects(whole.turns.send(chatId, { messageId: "guard-early", text: "no" }), { code: "refused", message: /not confirmed/ });
    await assert.rejects(whole.handoff.start(chatId, "other-computer"), { code: "refused", reason: "import_unfinished" });
    await assert.rejects(whole.handoff.retry(chatId), { code: "refused", reason: "import_unfinished" });
    // A move can still wait from before, when the chat was deleted and imported again under its old id.
    await assert.rejects(whole.handoff.proceed(chatId, "start"), { code: "refused", reason: "import_unfinished" });
    await assert.rejects(whole.handoff.proceed(chatId, "go"), { code: "refused", reason: "import_unfinished" });
    assert.equal(await whole.handoff.proceed(chatId, "hold"), "over");
    assert.equal(calls.length, 0, "no account check and no message before the mode is safe");
    release.resolve();
    await until(async () => (await whole.threads.list()).find((entry) => entry.id === chatId)?.permissionMode === "approval-required", "safe");
    calls.length = 0;
    await whole.turns.send(chatId, { messageId: "guard-later", text: "yes" });
    assert.ok(calls.includes("server.getConfig"), "the account check runs now");
    await assert.rejects(whole.handoff.start(chatId, "other-computer"), { code: "not_found", message: /not linked/ });
  } finally {
    release.resolve();
    await whole.close();
    t.mock.restoreAll();
    chat = await open();
  }
});

test("the connection drops between the import and the mode change, and comes back by itself", async () => {
  const other = join(realpathSync(makeBaseDir()), "dropped-project");
  mkdirSync(other);
  const session = "019a0000-1111-7222-8333-777777777777";
  codexSession(session, other);
  await chat.close();
  let drops = 0;
  chat = await open(async () => {
    if (drops++ > 0) return;
    for (const socket of sockets) socket.close();
    await new Promise((resolve) => setTimeout(resolve, 100));
  });
  const entry = (await chat.import.scan()).find((candidate) => candidate.folder === other)!;
  await chat.import.import([entry.id]);
  assert.ok(drops > 0);
  await until(async () => (await modeOf(`import:codex:${session}`)) === "approval-required", "the mode after the reconnect");
  assert.ok(drops > 1, "the first change was lost");
});
