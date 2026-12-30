/** Checkpoints, diffs and rewind in real Git worktrees, with a fake CLI that edits files. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import { after, before, test } from "node:test";
import { createCheckpoints } from "../src/checkpoints.ts";
import { T3Connection } from "../src/connection.ts";
import { newCommandId } from "../src/ids.ts";
import type { LocalChat, RewindFile, Sidecar } from "../src/index.ts";
import { createMcp } from "../src/mcp.ts";
import { Shell } from "../src/shell.ts";
import { createStream } from "../src/stream.ts";
import { ORCHESTRATION, id } from "../src/t3.ts";
import { startSidecar } from "../src/sidecar.ts";
import { createThreads } from "../src/threads.ts";
import { createTurns } from "../src/turns.ts";
import { createWorktrees } from "../src/worktrees.ts";
import { adapterDir, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const ACCOUNT = "skynet_files";
let sidecar: Sidecar;
let chat: LocalChat;
let repo: string;
/** Skips the adapter's own checks, to see T3's answer. Shared, because a second sign-in ends the first. */
let t3: T3Connection;
let shell: Shell;

const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

before(async () => {
  const baseDir = makeBaseDir();
  const options = sidecarOptions(baseDir);
  const settings = options.initialSettings as { providerInstances: Record<string, unknown> };
  settings.providerInstances[ACCOUNT] = {
    driver: "acpRegistry",
    displayName: "Skynet file agent",
    enabled: true,
    config: { source: "local", commandPath: options.nodePath, commandArgs: [join(adapterDir, "fake/checkpoints-agent.ts")] },
  };
  // The sandbox blocks the git of Xcode in /Applications. This one runs.
  sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
  t3 = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  shell = new Shell(t3);
  const context = { connection: t3, shell };
  chat = {
    threads: createThreads(context, createMcp(context)),
    stream: createStream(context),
    turns: createTurns(context),
    checkpoints: createCheckpoints(context),
    worktrees: createWorktrees(context),
  } as LocalChat;
  repo = join(baseDir, "project");
  mkdirSync(repo);
  git(repo, "init", "-q", "-b", "main");
  writeFileSync(join(repo, "base.txt"), "base\n");
  writeFileSync(join(repo, ".gitignore"), "ignored.txt\n");
  git(repo, "add", ".");
  git(repo, "commit", "-qm", "base");
});
after(async () => {
  shell?.close();
  await t3?.close();
  await sidecar?.stop();
});

async function askT3ToRestore(chatId: string, checkpointId: string): Promise<string> {
  const { scopeId } = (await chat.checkpoints.list(chatId)).find((entry) => entry.id === checkpointId)!;
  const commandId = newCommandId();
  try {
    await t3.command({ type: "checkpoint.rollback", commandId, threadId: id<never>(chatId), scopeId: id<never>(scopeId), checkpointId: id<never>(checkpointId), restoreFiles: true });
  } catch (error) {
    return (error as Error).message;
  }
  for (let round = 0; round < 100; round++) {
    const { thread } = await t3.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId), fields: ["runs"] });
    if (thread.rollbackFailure?.requestId === commandId) return thread.rollbackFailure.message;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return "no refusal";
}

async function open(chatId: string, worktree: string | null) {
  await chat.threads.create({
    id: chatId, folder: repo, title: chatId, model: { account: ACCOUNT, model: "default" }, permissionMode: "full-access",
    ...(worktree ? { workspace: { type: "existing-worktree", path: worktree } as const } : {}),
  });
  const view = watch(chat, chatId);
  let turns = 0;
  return {
    view,
    async send(text: string) {
      const index = turns++;
      await chat.turns.send(chatId, { messageId: `${chatId}-${crypto.randomUUID()}`, text });
      await view.frame("turn_end", index);
    },
  };
}

/** A worktree chat with two turns: turn 1 writes a.txt and changes base.txt, turn 2 changes a.txt and adds two files. */
async function twoTurns(chatId: string) {
  const { path } = await chat.worktrees.create({ folder: repo, baseRef: "main", branch: `t/${chatId}` });
  const thread = await open(chatId, path);
  await thread.send("[[write:a.txt=one]][[write:base.txt=changed]]");
  await thread.send("[[write:a.txt=two]][[write:שלום/קובץ חדש.txt=new]][[write:ignored.txt=kept]]");
  // T3 takes the checkpoint after the turn ends. An edit before that moment counts as the turn's.
  await chat.checkpoints.list(chatId);
  const file = (name: string) => (existsSync(join(path, name)) ? readFileSync(join(path, name), "utf8").trim() : null);
  const at = async (turn: number) => (await chat.checkpoints.list(chatId)).find((entry) => entry.turnNumber === turn)!.id;
  return { path, file, at, ...thread };
}

/** Looks first and then rewinds with files, as the UI does. */
async function rewindFiles(chatId: string, checkpointId: string, discardOtherEdits?: boolean) {
  const { changes } = await chat.checkpoints.rewindOptions(chatId, checkpointId);
  await chat.checkpoints.rewind(chatId, { checkpointId, restoreFiles: true, fingerprint: changes!.fingerprint, ...(discardOtherEdits ? { discardOtherEdits } : {}) });
}

/** Every file of the folder with its text. */
function contents(folder: string): Map<string, string> {
  const files = readdirSync(folder, { recursive: true, withFileTypes: true }).filter((entry) => entry.isFile() && entry.name !== ".git");
  const paths = files.map((entry) => join(entry.parentPath, entry.name)).filter((path) => !path.includes("/.git/"));
  return new Map(paths.map((path) => [relative(folder, path), readFileSync(path, "utf8")]));
}

/** What really happened to the files, in the form of the list. */
function difference(from: Map<string, string>, to: Map<string, string>): RewindFile[] {
  const files: RewindFile[] = [];
  for (const path of [...new Set([...from.keys(), ...to.keys()])].sort()) {
    if (from.get(path) === to.get(path)) continue;
    files.push({ path, kind: !to.has(path) ? "deleted" : from.has(path) ? "changed" : "restored" });
  }
  return files;
}

test("list and diff show each turn and the full chat", async () => {
  await twoTurns("list");
  const list = await chat.checkpoints.list("list");
  assert.deepEqual(list.map((entry) => [entry.turnNumber, entry.ready, entry.turnId !== null]), [[0, true, false], [1, true, true], [2, true, true]]);
  assert.deepEqual(list[1]!.files.map((entry) => entry.path).sort(), ["a.txt", "base.txt"]);
  const second = await chat.checkpoints.diff("list", 1, 2);
  assert.match(second, /-one\n\+two/);
  assert.doesNotMatch(second, /base\.txt/);
  const full = await chat.checkpoints.diff("list", 0, 2);
  assert.match(full, /-base\n\+changed/);
  assert.match(full, /\+two/);
  assert.doesNotMatch(full, /\+one/);
  assert.equal(await chat.checkpoints.diff("list", 2, 2), "");
});

test("a rewind without files changes only the conversation, and the CLI forgets the later turn", async () => {
  const { file, at, send, view } = await twoTurns("talk");
  await chat.checkpoints.rewind("talk", { checkpointId: await at(1), restoreFiles: false });
  assert.equal(file("a.txt"), "two");
  assert.deepEqual((await chat.checkpoints.list("talk")).map((entry) => entry.turnNumber), [0, 1]);
  await send("[[knows:a.txt=one]][[knows:a.txt=two]]");
  assert.match(view.reply(), /a\.txt=one: yes\. a\.txt=two: no\. /);
});

test("a rewind with files restores the worktree; ignored files stay", async () => {
  const { file, at, send, path } = await twoTurns("files");
  const head = git(path, "rev-parse", "HEAD");
  const { changes, ...options } = await chat.checkpoints.rewindOptions("files", await at(1));
  assert.deepEqual(options, { conversation: true, files: true, reason: null, reasonCode: null, otherEdits: [] });
  assert.deepEqual([changes!.total, changes!.files], [2, [{ path: "a.txt", kind: "changed" }, { path: "שלום/קובץ חדש.txt", kind: "deleted" }]]);
  await rewindFiles("files", await at(1));
  assert.deepEqual([file("a.txt"), file("base.txt"), file("שלום/קובץ חדש.txt"), file("ignored.txt")], ["one", "changed", null, "kept"]);
  assert.equal(git(path, "rev-parse", "HEAD"), head);

  await send("[[write:b.txt=again]]");
  assert.deepEqual((await chat.checkpoints.rewindOptions("files", await at(0))).otherEdits, []);
  await rewindFiles("files", await at(0));
  assert.deepEqual([file("a.txt"), file("base.txt"), file("b.txt")], [null, "base", null]);
});

test("changes made outside the chat are not lost without a clear yes", async () => {
  const { path, file, at } = await twoTurns("mine");
  writeFileSync(join(path, "base.txt"), "my edit\n");
  writeFileSync(join(path, "הערות שלי.txt"), "my file\n");
  const checkpointId = await at(1);
  assert.deepEqual((await chat.checkpoints.rewindOptions("mine", checkpointId)).otherEdits, ["base.txt", "הערות שלי.txt"]);
  await assert.rejects(rewindFiles("mine", checkpointId), { code: "refused", reason: "other_edits", message: /base\.txt, הערות שלי\.txt/ });
  assert.deepEqual([file("base.txt"), file("a.txt"), (await chat.checkpoints.list("mine")).length], ["my edit", "two", 3]);
  assert.equal(git(path, "diff", "--cached", "--name-only"), "", "the user's index must not change");

  await rewindFiles("mine", checkpointId, true);
  assert.deepEqual([file("base.txt"), file("הערות שלי.txt")], ["changed", null], "T3 removes both for good");
  assert.doesNotMatch(git(path, "for-each-ref"), /pre-rewind/, "T3 keeps no copy");
});

test("the list shows a change made between two turns, which T3 counts as a change of the next turn", async () => {
  const { path, file, at, send } = await twoTurns("between");
  await send("[[write:to delete.txt=1]][[write:ישן.txt=old]][[write:sub dir/keep.txt=1]]");
  const target = (await chat.checkpoints.list("between")).at(-1)!.id;
  // The user works while no turn runs.
  writeFileSync(join(path, "קובץ שלי.txt"), "mine\n");
  writeFileSync(join(path, "a.txt"), "my edit\n");
  writeFileSync(join(path, "ignored.txt"), "my ignored edit\n");
  rmSync(join(path, "to delete.txt"));
  renameSync(join(path, "ישן.txt"), join(path, "חדש עם רווח.txt"));
  await send("[[write:c.txt=three]]");
  const last = (await chat.checkpoints.list("between")).at(-1)!;
  assert.ok(last.files.some((entry) => entry.path === "קובץ שלי.txt"), "T3 gives the user's file to the turn");

  const { otherEdits, changes } = await chat.checkpoints.rewindOptions("between", target);
  assert.deepEqual(otherEdits, []);
  assert.deepEqual(changes!.files, [
    { path: "a.txt", kind: "changed" },
    { path: "c.txt", kind: "deleted" },
    { path: "to delete.txt", kind: "restored" },
    { path: "חדש עם רווח.txt", kind: "deleted" },
    { path: "ישן.txt", kind: "restored" },
    { path: "קובץ שלי.txt", kind: "deleted" },
  ]);
  const before = contents(path);
  await rewindFiles("between", target);
  assert.deepEqual(difference(before, contents(path)), changes!.files);
  assert.deepEqual([file("a.txt"), file("ignored.txt"), file("קובץ שלי.txt")], ["two", "my ignored edit", null]);
});

test("the list is exact when ignore rules changed, and for submodules, commits and nested repositories", async () => {
  const { path, at, send } = await twoTurns("rules");
  const library = join(repo, "..", "library");
  mkdirSync(library);
  git(library, "init", "-q", "-b", "main");
  writeFileSync(join(library, "lib.txt"), "lib\n");
  git(library, "add", ".");
  git(library, "commit", "-qm", "lib");
  git(path, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", library, "ספריה lib");
  await send("[[write:ספריה lib/more.txt=1]]");
  const target = (await chat.checkpoints.list("rules")).at(-1)!.id;

  // The turn hides one file with a new rule and shows another one that was ignored.
  await send("[[write:.gitignore=secret*]][[write:deep/.gitignore=*.log]][[write:cache/.gitignore=*]][[write:ספריה lib/lib.txt=changed]]");
  writeFileSync(join(path, "secret notes.txt"), "mine\n");
  writeFileSync(join(path, "deep", "x.log"), "mine\n");
  writeFileSync(join(path, "cache", "data"), "mine\n");
  writeFileSync(join(path, "ספריה lib", "שלי.txt"), "mine\n");
  git(path, "add", "a.txt");
  git(path, "commit", "-qm", "user commit");
  mkdirSync(join(path, "nested"));
  git(join(path, "nested"), "init", "-q", "-b", "main");
  writeFileSync(join(path, "nested", "n.txt"), "nested\n");
  git(join(path, "nested"), "add", ".");
  git(join(path, "nested"), "commit", "-qm", "nested");

  const { changes } = await chat.checkpoints.rewindOptions("rules", target);
  const before = contents(path);
  await rewindFiles("rules", target, true);
  const real = difference(before, contents(path));
  assert.deepEqual(changes!.files, real);
  assert.ok(real.some((entry) => entry.path === "secret notes.txt" && entry.kind === "deleted"), JSON.stringify(real));
  assert.ok(real.some((entry) => entry.path === "ספריה lib/lib.txt" && entry.kind === "changed"), JSON.stringify(real));
  assert.ok(await at(1));
});

test("a rewind with files refuses when the files or the chat changed after the look", async () => {
  const { path, file, at, send } = await twoTurns("stale");
  const checkpointId = await at(1);
  const look = async () => (await chat.checkpoints.rewindOptions("stale", checkpointId)).changes!.fingerprint;
  const rewind = (fingerprint?: string) => chat.checkpoints.rewind("stale", { checkpointId, restoreFiles: true, discardOtherEdits: true, ...(fingerprint ? { fingerprint } : {}) });
  assert.equal(await look(), await look());
  await assert.rejects(rewind(), { code: "invalid" });

  const steps: (() => unknown)[] = [
    () => writeFileSync(join(path, "new.txt"), "1\n"),
    // The same list, size and time: only the content differs.
    () => {
      writeFileSync(join(path, "new.txt"), "2\n");
      utimesSync(join(path, "new.txt"), 1, 1);
    },
    () => rmSync(join(path, "base.txt")),
    () => send("[[sleep:1]]"),
  ];
  for (const change of steps) {
    const seen = await look();
    await change();
    await assert.rejects(rewind(seen), { code: "refused", reason: "changed_since_check" });
  }
  assert.deepEqual([file("a.txt"), file("new.txt"), file("base.txt")], ["two", "2", null]);
  await rewind(await look());
  assert.deepEqual([file("a.txt"), file("new.txt"), file("base.txt")], ["one", null, "changed"]);
});

test("a long list is cut, and the total stays right", async () => {
  const { path, at } = await twoTurns("many");
  for (let index = 0; index < 600; index++) writeFileSync(join(path, `file ${index}.txt`), "x\n");
  const { changes, otherEdits } = await chat.checkpoints.rewindOptions("many", await at(1));
  assert.deepEqual([changes!.files.length, changes!.total, otherEdits.length], [500, 602, 600]);
});

test("a chat in the project folder rewinds only the conversation, and T3 agrees", async () => {
  const { send } = await open("root", null);
  await send("[[write:root.txt=one]]");
  const [start] = await chat.checkpoints.list("root");
  const options = await chat.checkpoints.rewindOptions("root", start!.id);
  assert.deepEqual([options.conversation, options.files], [true, false]);
  assert.match(options.reason!, /project folder/);
  await assert.rejects(chat.checkpoints.rewind("root", { checkpointId: start!.id, restoreFiles: true, fingerprint: "x" }), { code: "refused", reason: "project_folder", message: /project folder/ });
  assert.match(await askT3ToRestore("root", start!.id), /requires an isolated worktree/);
  await chat.checkpoints.rewind("root", { checkpointId: start!.id, restoreFiles: false });
  assert.equal(readFileSync(join(repo, "root.txt"), "utf8"), "one\n");
});

test("files stay when another chat uses the same worktree", async () => {
  const { path, at, file } = await twoTurns("shared");
  await open("guest", path);
  const options = await chat.checkpoints.rewindOptions("shared", await at(1));
  assert.deepEqual([options.conversation, options.files], [true, false]);
  assert.match(options.reason!, /"guest"/);
  await assert.rejects(chat.checkpoints.rewind("shared", { checkpointId: await at(1), restoreFiles: true, fingerprint: "x" }), { code: "refused", reason: "in_use" });
  assert.match(await askT3ToRestore("shared", await at(1)), /requires an isolated worktree/);
  assert.equal(file("a.txt"), "two");
});

test("files stay when a fork uses the same worktree", async () => {
  const { at, file } = await twoTurns("forked");
  await chat.threads.fork({ chatId: "forked", newChatId: "forked-2" });
  const options = await chat.checkpoints.rewindOptions("forked", await at(1));
  assert.equal(options.files, false);
  assert.match(options.reason!, /forked/);
  assert.match(await askT3ToRestore("forked", await at(1)), /requires an isolated worktree/);
  assert.equal(file("a.txt"), "two");
});

test("a running turn, the newest point and an unknown checkpoint are refused", async () => {
  const { at, view } = await twoTurns("busy");
  await assert.rejects(chat.checkpoints.rewind("busy", { checkpointId: await at(2), restoreFiles: false }), { reason: "nothing_after", message: /Nothing happened/ });
  await assert.rejects(chat.checkpoints.rewind("busy", { checkpointId: "nope", restoreFiles: false }), { code: "not_found" });
  await assert.rejects(chat.checkpoints.rewind("busy", { checkpointId: await at(1) } as never), { code: "invalid" });
  await chat.turns.send("busy", { messageId: "busy-3", text: "[[sleep:3000]]" });
  const busy = await chat.checkpoints.rewindOptions("busy", await at(1));
  assert.match(busy.reason!, /running or queued/);
  assert.deepEqual([busy.reasonCode, busy.changes], ["running", null]);
  await view.frame("turn_end", 2);
});
