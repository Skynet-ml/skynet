/** Chat management: worktrees, forks and their tool servers, history, search, archive, pin, delete. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { openLocalChat, type ChatSnapshot, type ChatSummary, type LocalChat, type Sidecar, type Workspace } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, adapterDir, makeBaseDir, sidecarOptions } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let baseDir: string;
let folder: string;
const model = { account: FAKE_ACCOUNT, model: "default" };

const git = (cwd: string, ...args: string[]) =>
  execFileSync("/usr/bin/git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" }).trim();

before(async () => {
  baseDir = makeBaseDir();
  const options = sidecarOptions(baseDir);
  // The sandbox blocks the git of Xcode in /Applications. This one runs.
  sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
  folder = join(baseDir, "project");
  mkdirSync(folder);
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "a\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "first");
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const create = (id: string, extra: { title?: string; workspace?: Workspace; toolServer?: { url: string; token: string } } = {}) =>
  chat.threads.create({ id, folder, title: extra.title ?? id, model, permissionMode: "full-access", ...extra });

const texts = (snapshot: ChatSnapshot, role: string) => snapshot.messages.filter((message) => message.role === role).map((message) => message.text);

let messageNumber = 0;
/** Sends a message, waits for the end of its turn and accepts each request. Gives the answer text. */
async function ask(chatId: string, text: string): Promise<{ turnId: string; answer: string }> {
  const messageId = `t-${++messageNumber}`;
  let stop = () => {};
  const answered = new Set<string>();
  try {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`No turn end in ${chatId}`)), 40_000);
      let ready = false;
      stop = chat.stream.open(chatId, (update) => {
        if (update.type === "error") reject(update.error);
        if (update.type === "snapshot" && !ready) {
          ready = true;
          chat.turns.send(chatId, { messageId, text }).catch(reject);
        }
        if (update.type !== "frame") return;
        if (update.frame.event === "pending_approval" && !answered.has(update.frame.data.id)) {
          answered.add(update.frame.data.id);
          chat.approvals.answerApproval(chatId, { requestId: update.frame.data.id, decision: "accept" }).catch(reject);
        }
        if (update.frame.event === "turn_end") {
          clearTimeout(timer);
          resolve();
        }
      });
    });
  } finally {
    stop();
  }
  const { messages } = await chat.threads.get(chatId);
  const turnId = messages.find((message) => message.id === messageId)?.turnId;
  assert.ok(turnId, "the message has a turn");
  return { turnId, answer: messages.find((message) => message.role === "assistant" && message.turnId === turnId)?.text ?? "" };
}

test("list and watch show a new chat; the same id twice is refused", async () => {
  const seen: ReadonlyArray<ChatSummary>[] = [];
  const stop = chat.threads.watch((chats) => seen.push(chats), assert.ifError);
  await create("listed", { title: "Listed" });
  stop();
  const count = seen.length;
  assert.ok(seen.at(-1)!.some((entry) => entry.id === "listed" && entry.folder === folder));
  assert.ok((await chat.threads.list()).some((entry) => entry.title === "Listed"));
  await assert.rejects(create("listed"), { code: "invalid" });
  await chat.threads.rename("listed", "After stop");
  assert.equal(seen.length, count, "no call after stop");
  // T3 reads the git identity of a new folder a moment later. The list must survive that.
  await new Promise((resolve) => setTimeout(resolve, 1000));
  assert.ok((await chat.threads.list()).some((entry) => entry.id === "listed"));
});

test("several first chats at once in one new folder share its project", async () => {
  for (let round = 0; round < 3; round++) {
    const fresh = join(baseDir, `fresh-${round}`);
    mkdirSync(fresh);
    const ids = Array.from({ length: 6 }, (_, index) => `fresh-${round}-${index}`);
    await Promise.all(ids.map((id) => chat.threads.create({ id, folder: fresh, title: id, model, permissionMode: "approval-required" })));
    const listed = (await chat.threads.list()).filter((entry) => entry.folder === fresh);
    assert.deepEqual(listed.map((entry) => entry.id).sort(), ids);
  }
  const slash = await chat.threads.create({ id: "slash", folder: `${join(baseDir, "fresh-0")}/`, title: "slash", model, permissionMode: "approval-required" });
  assert.equal(slash.folder, join(baseDir, "fresh-0"));
});

test("rename, archive, pin and delete", async () => {
  const tools = await startFakeToolServer("managed");
  try {
    await create("managed", { toolServer: tools });
    await chat.threads.rename("managed", "  New name ");
    await chat.threads.setPinned("managed", true);
    assert.deepEqual((({ title, pinned }) => ({ title, pinned }))((await chat.threads.get("managed")).chat), { title: "New name", pinned: true });
    await chat.threads.setPinned("managed", false);
    await chat.threads.setArchived("managed", true);
    const archived = (await chat.threads.list()).find((entry) => entry.id === "managed");
    assert.deepEqual([archived?.archived, archived?.pinned], [true, false]);
    // A new connection reads the whole list again. T3 ends the old session when the same token signs in again.
    await chat.close();
    chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    assert.equal((await chat.threads.list()).find((entry) => entry.id === "managed")?.archived, true);
    assert.deepEqual(await chat.threads.linkTitles(["managed", "nobody"]), [{ chatId: "managed", title: "New name", folder }]);
    assert.deepEqual(await chat.threads.linkTitles([]), []);
    await chat.threads.setArchived("managed", false);
    assert.equal((await chat.threads.get("managed")).chat.archived, false);
    const settings = join(baseDir, "userdata", "settings.json");
    assert.ok(readFileSync(settings, "utf8").includes(chat.mcp.serverName("managed")));
    await chat.threads.delete("managed");
    assert.ok(!(await chat.threads.list()).some((entry) => entry.id === "managed"));
    assert.ok(!readFileSync(settings, "utf8").includes(chat.mcp.serverName("managed")), "its tool server is gone");
    assert.deepEqual(await chat.threads.linkTitles(["managed"]), []);
    await assert.rejects(chat.threads.get("managed"), { code: "not_found" });
    await assert.rejects(chat.threads.rename("managed", "x"), { code: "not_found" });
  } finally {
    await tools.stop();
  }
});

test("create in a new worktree, with its own tools from the first message", async () => {
  const tools = await startFakeToolServer("tree");
  try {
    const made = await create("tree", { workspace: { type: "new-worktree", baseRef: "main", branch: "work/tree" }, toolServer: tools });
    assert.equal(made.branch, "work/tree");
    assert.ok(made.worktreePath && made.worktreePath !== folder && existsSync(join(made.worktreePath, "a.txt")));
    assert.equal(git(made.worktreePath, "branch", "--show-current"), "work/tree");
    assert.match((await ask("tree", "[[mcp:whoami]]")).answer, /owner=tree/);

    const shared = await create("shared-tree", { workspace: { type: "existing-worktree", path: made.worktreePath, branch: "work/tree" } });
    assert.deepEqual([shared.worktreePath, shared.branch], [made.worktreePath, "work/tree"]);
  } finally {
    await tools.stop();
  }
});

test("a worktree that cannot start leaves no chat behind", async () => {
  await assert.rejects(create("bad-base", { workspace: { type: "new-worktree", baseRef: "no-such-branch" } }), { code: "refused" });
  const plain = join(baseDir, "plain");
  mkdirSync(plain);
  await assert.rejects(
    chat.threads.create({ id: "no-git", folder: plain, title: "x", model, permissionMode: "full-access", workspace: { type: "new-worktree", baseRef: "main" } }),
    { code: "invalid" },
  );
  assert.ok(!(await chat.threads.list()).some((entry) => entry.id === "bad-base" || entry.id === "no-git"));
});

test("a fork uses its own tool server and never the source's", async () => {
  const source = await startFakeToolServer("source");
  const own = await startFakeToolServer("fork");
  const treeOwn = await startFakeToolServer("fork-tree");
  try {
    await create("source", { toolServer: source });
    const first = await ask("source", "[[say:first answer]]");
    await ask("source", "[[say:second answer]][[mcp:whoami]]");
    assert.equal(source.calls.length, 1);

    await assert.rejects(chat.threads.fork({ chatId: "source", newChatId: "no-tools" }), { code: "invalid" });

    const end = await chat.threads.fork({ chatId: "source", newChatId: "fork", toolServer: own });
    assert.deepEqual([end.parentId, end.worktreePath, end.permissionMode], ["source", null, "full-access"]);
    assert.deepEqual(texts(await chat.threads.get("fork"), "user").length, 2, "the fork shows both source messages");
    const { answer } = await ask("fork", "[[servers]][[mcp:whoami]]");
    assert.match(answer, /owner=fork/);
    assert.ok(answer.includes(chat.mcp.serverName("fork")) && !answer.includes(chat.mcp.serverName("source")), answer);
    // T3 gives the source's text to the fork's CLI, so the fake also repeats the source's tool call.
    assert.ok(own.calls.length >= 1);

    const middle = await chat.threads.fork({
      chatId: "source", newChatId: "fork-tree", afterTurnId: first.turnId, title: "From the first answer",
      workspace: { type: "new-worktree", baseRef: "main" }, toolServer: treeOwn,
    });
    assert.equal(middle.title, "From the first answer");
    assert.ok(middle.worktreePath && existsSync(join(middle.worktreePath, "a.txt")));
    assert.equal(texts(await chat.threads.get("fork-tree"), "user").length, 1, "only the messages up to the chosen turn");
    const inTree = (await ask("fork-tree", "[[servers]][[mcp:whoami]]")).answer;
    assert.match(inTree, /owner=fork-tree/);
    assert.ok(!inTree.includes(chat.mcp.serverName("source")));

    assert.equal(source.calls.length, 1, "no fork called the source's server");
    assert.match((await ask("source", "[[mcp:whoami]]")).answer, /owner=source/);
  } finally {
    await Promise.all([source.stop(), own.stop(), treeOwn.stop()]);
  }
});

test("a fork of a worktree chat shares it, or goes back to the project folder", async () => {
  const tree = await create("wt", { workspace: { type: "new-worktree", baseRef: "main", branch: "work/wt" } });
  await ask("wt", "[[say:hi]]");
  assert.equal((await chat.threads.fork({ chatId: "wt", newChatId: "wt-same" })).worktreePath, tree.worktreePath);
  assert.equal((await chat.threads.fork({ chatId: "wt", newChatId: "wt-folder", workspace: { type: "folder" } })).worktreePath, null);
  await assert.rejects(
    chat.threads.fork({ chatId: "wt", newChatId: "wt-bad", workspace: { type: "new-worktree", baseRef: "nope" } }),
    { code: "refused" },
  );
  assert.ok(!(await chat.threads.list()).some((entry) => entry.id === "wt-bad"));
});

test("search finds message text and titles", async () => {
  await create("findable", { title: "Zebra crossing" });
  await ask("findable", "[[say:the quokka sleeps]]");
  const byText = await chat.threads.search("quokka");
  assert.deepEqual(byText.map((result) => result.chatId), ["findable"]);
  assert.match(byText[0]!.snippet, /quokka/);
  assert.deepEqual((await chat.threads.search("zebra")).map((result) => result.chatId), ["findable"]);
  assert.deepEqual(await chat.threads.search(" "), []);
});

test("search leaves out the text that Skynet adds to a message", async () => {
  const notes = '\n\n<skynet_context id="0123456789ab">\nUse the walrus tool.\n</skynet_context>';
  await create("with-notes");
  await ask("with-notes", `[[say:fine]] paint the narwhal${notes}`);
  assert.deepEqual(await chat.threads.search("walrus"), []);
  assert.deepEqual(await chat.threads.search("'narwhal'"), [{ chatId: "with-notes", snippet: "[[say:fine]] paint the narwhal" }]);
  await create("with-words");
  await ask("with-words", `[[say:fine]] feed the walrus${notes}`);
  assert.deepEqual(await chat.threads.search("walrus"), [{ chatId: "with-words", snippet: "[[say:fine]] feed the walrus" }]);
});

test("get gives the newest turns and loadEarlier adds the older ones", async () => {
  await create("long");
  const count = Number(process.env["LONG_TURNS"] ?? 30);
  for (let index = 0; index < count; index++) await ask("long", `[[say:answer ${index}.]]`);
  let snapshot = await chat.threads.get("long");
  assert.ok(snapshot.hasEarlier, `a window, got ${texts(snapshot, "user").length} of ${count}`);
  let shown = texts(snapshot, "user").length;
  assert.ok(shown < count);
  while (snapshot.hasEarlier) {
    snapshot = await chat.threads.loadEarlier("long");
    const now = texts(snapshot, "user").length;
    assert.ok(now > shown, "each call adds turns");
    shown = now;
  }
  assert.deepEqual(texts(snapshot, "user"), Array.from({ length: count }, (_, index) => `[[say:answer ${index}.]]`));
  assert.deepEqual(texts(snapshot, "assistant"), Array.from({ length: count }, (_, index) => `answer ${index}.`));
});

test("loadEarlier goes past the steps of a long turn to the messages before it", async () => {
  await create("steps");
  await ask("steps", "[[say:the walrus is here]]");
  // T3 folds the steps of a turn that ended well, so this one still works.
  await chat.turns.send("steps", { messageId: "long-turn", text: "[[steps:1700]] [[say:end]] [[sleep:60000]]" });
  let snapshot = await chat.threads.get("steps");
  for (let tries = 0; !texts(snapshot, "assistant").includes("end") && tries < 200; tries++) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    snapshot = await chat.threads.get("steps");
  }
  assert.ok(snapshot.hasEarlier);
  for (let shown = 0; snapshot.hasEarlier && snapshot.messages.length > shown; ) {
    shown = snapshot.messages.length;
    snapshot = await chat.threads.loadEarlier("steps");
  }
  assert.deepEqual([snapshot.hasEarlier, texts(snapshot, "assistant")[0]], [false, "the walrus is here"]);
  await chat.turns.stop("steps");
});

test("find gives each message of a chat that holds the text, also in parts that are not loaded", async () => {
  await create("find");
  for (let index = 0; index < 22; index++) await ask("find", `[[say:${index % 2 ? "Walrus, walrus" : "a seal"} ${index}.]] next`);
  const opened = await chat.threads.get("find");
  assert.ok(opened.hasEarlier);
  const all = await chat.threads.find("find", " walrus ");
  let snapshot = opened;
  while (snapshot.hasEarlier) snapshot = await chat.threads.loadEarlier("find");
  const asked = snapshot.messages.filter((message) => message.role === "user" && /walrus/i.test(message.text)).map((message) => message.id);
  assert.equal(asked.length, 11);
  assert.equal(all.length, 22, "11 messages and their answers, more than one answer of T3 names");
  assert.deepEqual(asked.filter((id) => !all.includes(id)), []);
  assert.deepEqual(await chat.threads.find("find", "no such text"), []);
  assert.deepEqual(await chat.threads.find("find", "  "), []);
  await assert.rejects(chat.threads.find("no-chat", "walrus"), { code: "not_found" });
});

test("resume continues an old CLI session under our chat id, and a bad session leaves no chat", async () => {
  // The fake agent with stored sessions, as a second account. Every Claude and Codex path is a file that does not exist.
  const { nodePath } = sidecarOptions(baseDir);
  const missing = join(baseDir, "no-such-cli");
  const oldAccount = "skynet_old";
  const add = (account: string, driver: string, config: object) =>
    chat.providers.save({ account, driver, name: account, enabled: true, config } as Parameters<LocalChat["providers"]["save"]>[0]);
  await add(oldAccount, "acpRegistry", { source: "local", commandPath: nodePath, commandArgs: [join(adapterDir, "fake/import-acp-agent.ts"), folder] });
  await add("old_claude", "claudeAgent", { binaryPath: missing });
  const resume = (id: string, sessionId: string, extra: object = {}) =>
    chat.threads.create({ id, folder, title: id, model: { account: oldAccount, model: "default" }, permissionMode: "approval-required", resume: { sessionId }, ...extra });
  const exists = async (id: string) => (await chat.threads.list()).some((entry) => entry.id === id);

  // T3 knows that the agent has a session list only after its first check of the agent.
  for (let tries = 0; !(await exists("old-chat")); tries++) {
    await resume("old-chat", "old-2").catch((error) => {
      if (error.code !== "unsupported" || tries > 50) throw error;
    });
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  assert.equal((await chat.threads.get("old-chat")).chat.permissionMode, "approval-required");
  assert.match((await ask("old-chat", "go on")).answer, /continued old-2/);

  const refusals: ReadonlyArray<readonly [string, object, object]> = [
    ["", {}, { code: "invalid", message: /empty/ }],
    ["never-seen", {}, { code: "not_found", message: /no session never-seen/ }],
    ["elsewhere", {}, { code: "invalid", message: /belongs to the folder/ }],
    ["old-2", {}, { code: "invalid", message: /old-chat already continues/ }],
    ["old-1", { workspace: { type: "new-worktree", baseRef: "main" } }, { code: "invalid", message: /own folder/ }],
    ["old-1", { model: { account: "nobody", model: "default" } }, { code: "not_found", message: /no account/ }],
    ["old-1", { model }, { code: "unsupported", message: /no session list/ }],
  ];
  for (const [sessionId, extra, expected] of refusals) {
    await assert.rejects(resume("refused", sessionId, extra), expected);
    assert.equal(await exists("refused"), false);
  }
  await chat.threads.create({ id: "open-mode", folder, title: "x", model: { account: oldAccount, model: "default" }, permissionMode: "full-access", resume: { sessionId: "old-1" } });
  assert.equal((await chat.threads.get("open-mode")).chat.permissionMode, "full-access", "the caller's mode");

  // Claude: T3 stores the id and starts nothing. A second chat of the same session is refused.
  const claude = { model: { account: "old_claude", model: "default" } };
  await resume("old-claude", "11111111-2222-4333-8444-555555555555", claude);
  assert.equal((await chat.threads.get("old-claude")).chat.permissionMode, "approval-required");
  await assert.rejects(resume("refused", "11111111-2222-4333-8444-555555555555", claude), { code: "invalid", message: /old-claude already continues/ });
});
