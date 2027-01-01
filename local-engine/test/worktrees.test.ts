/** Git worktrees: create, list, remove, and the progress of a new one. Paths have spaces and Hebrew letters. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import { newCommandId } from "../src/ids.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { Shell } from "../src/shell.ts";
import { id, ORCHESTRATION } from "../src/t3.ts";
import { createTurns } from "../src/turns.ts";
import type { WorktreeSetupProgress } from "../src/types.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

before(async () => {
  const baseDir = makeBaseDir();
  const options = sidecarOptions(baseDir);
  // The sandbox blocks the git of Xcode in /Applications. This one runs.
  sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
  folder = join(baseDir, "הפרויקט שלי test");
  mkdirSync(folder);
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "a\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const create = (branch: string) => chat.worktrees.create({ folder, baseRef: "main", branch });

test("listRefs gives every page, and marks the current and the remote branches", async () => {
  const head = git(folder, "rev-parse", "HEAD").trim();
  execFileSync("git", ["update-ref", "--stdin"], { cwd: folder, input: Array.from({ length: 250 }, (_, index) => `create refs/heads/many/${index} ${head}\n`).join("") });
  git(folder, "remote", "add", "origin", folder);
  git(folder, "update-ref", "refs/remotes/origin/only-remote", head);
  const refs = await chat.worktrees.listRefs(folder);
  assert.equal(refs.filter((ref) => ref.name.startsWith("many/")).length, 250);
  assert.deepEqual(refs.filter((ref) => ref.current).map((ref) => ref.name), ["main"]);
  assert.equal(refs.find((ref) => ref.name.includes("only-remote"))?.isRemote, true);
  git(folder, "remote", "remove", "origin");
});

test("create and remove work with spaces and Hebrew letters, and the branch stays", async () => {
  const made = await create("ענף/ניסיון");
  assert.equal(made.branch, "ענף/ניסיון");
  assert.ok(made.path.includes("הפרויקט שלי test"), made.path);
  assert.ok(existsSync(join(made.path, "a.txt")));
  await chat.worktrees.remove({ folder, path: made.path, force: false });
  assert.equal(existsSync(made.path), false);
  assert.match(git(folder, "-c", "core.quotepath=false", "branch", "--list", "ענף/*"), /ענף\/ניסיון/);
  await chat.worktrees.remove({ folder, path: made.path, force: false });
});

test("a worktree of a commit has no branch", async () => {
  const made = await chat.worktrees.create({ folder, baseRef: git(folder, "rev-parse", "HEAD").trim() });
  assert.equal(made.branch, null);
});

test("a dirty worktree needs force: changed files and new files", async () => {
  for (const [branch, name] of [["changed", "a.txt"], ["untracked", "קובץ חדש.txt"]] as const) {
    const { path } = await create(branch);
    writeFileSync(join(path, name), "work\n");
    await assert.rejects(chat.worktrees.remove({ folder, path, force: false }), { code: "refused", reason: "dirty", message: /modified or untracked/ });
    await assert.rejects(chat.worktrees.remove({ folder, path } as never), { code: "refused" });
    assert.ok(existsSync(join(path, name)));
    await chat.worktrees.remove({ folder, path, force: true });
    assert.equal(existsSync(path), false);
  }
});

test("a worktree that a chat uses is not removed, also with force", async () => {
  const { path } = await create("used");
  await chat.threads.create({
    id: "user", folder, title: "User", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required",
    workspace: { type: "existing-worktree", path, branch: "used" },
  });
  for (const force of [false, true]) {
    await assert.rejects(chat.worktrees.remove({ folder, path, force }), { code: "refused", reason: "in_use", message: /still used by a thread/ });
  }
  assert.ok(existsSync(join(path, "a.txt")));
});

test("info says if a worktree is dirty and which chats use it", async () => {
  const { path } = await create("מידע-info");
  assert.deepEqual(await chat.worktrees.info(path), { dirty: false, chats: [] });
  writeFileSync(join(path, "קובץ חדש.txt"), "work\n");
  await chat.threads.create({
    id: "reader", folder, title: "קורא", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required",
    workspace: { type: "existing-worktree", path, branch: "מידע-info" },
  });
  assert.deepEqual(await chat.worktrees.info(path), { dirty: true, chats: [{ id: "reader", title: "קורא", archived: false }] });
  await chat.threads.setArchived("reader", true);
  assert.deepEqual((await chat.worktrees.info(path)).chats, [{ id: "reader", title: "קורא", archived: true }]);
  await assert.rejects(chat.worktrees.remove({ folder, path, force: true }), { reason: "in_use" }, "T3 counts archived chats too");
  await assert.rejects(chat.worktrees.info(join(folder, "nowhere")), { code: "refused", reason: "not_a_worktree" });
});

test("the project folder and other folders are not removed", async () => {
  const other = join(folder, "..", "other");
  mkdirSync(other);
  await assert.rejects(chat.worktrees.remove({ folder, path: folder, force: true }), { code: "refused", reason: "project_folder" });
  await assert.rejects(chat.worktrees.remove({ folder, path: other, force: true }), { code: "refused", reason: "not_a_worktree" });
  assert.ok(existsSync(join(folder, "a.txt")) && existsSync(other));
});

test("watchSetup follows the setup of a new worktree", async () => {
  const phases: WorktreeSetupProgress[] = [];
  let stop = () => {};
  const finished = new Promise<void>((resolve, reject) => {
    setTimeout(() => reject(new Error(`No end: ${JSON.stringify(phases)}`)), 20_000).unref();
    stop = chat.worktrees.watchSetup("fresh", (state) => {
      phases.push(state);
      if (state.phase !== "running") resolve();
    }, reject);
  });
  try {
    await chat.threads.create({
      id: "fresh", folder, title: "Fresh", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required",
      workspace: { type: "new-worktree", baseRef: "main", branch: "fresh" },
    });
    await finished;
  } finally {
    stop();
  }
  assert.equal(phases[0]?.phase, "running");
  const last = phases.at(-1)!;
  assert.equal(last.phase, "done");
  assert.equal(last.error, null);
  assert.ok(Date.parse(last.endedAt!) >= Date.parse(last.startedAt));
  const checkout = last.stages.find((stage) => stage.id === "checkout")!;
  assert.equal(checkout.status, "done");
  assert.ok(Date.parse(checkout.endedAt!) >= Date.parse(checkout.startedAt!));
  assert.deepEqual(last.stages.map((stage) => stage.id), ["fetch", "checkout", "submodules", "setup-script", "agent"]);
});

test("cancelSetup stops a running setup, and says when there is none", async () => {
  // Git runs this hook at the end of a checkout, so the setup is still there when the stop comes.
  const hook = join(folder, ".git", "hooks", "post-checkout");
  mkdirSync(join(folder, ".git", "hooks"), { recursive: true });
  writeFileSync(hook, "#!/bin/sh\nexec sleep 30\n", { mode: 0o755 });
  const phases: string[] = [];
  let stop = () => {};
  try {
    const cancelled = new Promise<boolean>((resolve, reject) => {
      setTimeout(() => reject(new Error(`No setup: ${phases.join()}`)), 20_000).unref();
      stop = chat.worktrees.watchSetup("stopped", (state) => {
        phases.push(state.phase);
        if (state.phase === "running" && phases.length === 1) chat.worktrees.cancelSetup("stopped").then(resolve, reject);
      }, reject);
    });
    const made = chat.threads.create({
      id: "stopped", folder, title: "Stopped", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required",
      workspace: { type: "new-worktree", baseRef: "main", branch: "stopped" },
    }).catch(() => undefined);
    assert.equal(await cancelled, true);
    await made;
    for (let wait = 0; wait < 100 && phases.at(-1) === "running"; wait++) await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(phases.at(-1), "cancelled");
  } finally {
    stop();
    rmSync(hook);
  }
  assert.equal(await chat.worktrees.cancelSetup("fresh"), false);
});

test("the general worktree settings change one at a time", async () => {
  const start = await chat.worktrees.settings();
  assert.deepEqual(start, { directory: "", startFromRemote: true, submodules: null, envMode: null });
  assert.deepEqual(await chat.worktrees.changeSettings({ envMode: "worktree" }), { ...start, envMode: "worktree" });
  assert.deepEqual(await chat.worktrees.changeSettings({ envMode: null }), start);
  assert.deepEqual(await chat.worktrees.changeSettings({ submodules: "top-level" }), { ...start, submodules: "top-level" });
  assert.deepEqual(await chat.worktrees.changeSettings({ startFromRemote: false, submodules: null }), { ...start, startFromRemote: false });
  await chat.worktrees.changeSettings(start);
});

test("a new chat works where the project, the general choice or the project's t3.json says", async () => {
  const project = join(makeBaseDir(), "place");
  mkdirSync(project, { recursive: true });
  const mode = () => chat.worktrees.newChatMode(project);
  assert.equal(await mode(), "local");
  writeFileSync(join(project, "t3.json"), "no JSON");
  assert.equal(await mode(), "local");
  writeFileSync(join(project, "t3.json"), JSON.stringify({ defaultThreadEnvMode: "worktree" }));
  assert.equal(await mode(), "worktree");
  await chat.worktrees.changeSettings({ envMode: "local" });
  assert.equal(await mode(), "local");
  await chat.projectRules.change(project, { set: { envMode: "worktree" } });
  assert.equal(await mode(), "worktree");
  await chat.projectRules.change(project, { reset: ["envMode"] });
  await chat.worktrees.changeSettings({ envMode: null });
});

test("a project's own worktree commands need the user's approval of the exact text", async () => {
  assert.deepEqual(await chat.worktrees.layoutCommands(join(folder, "unknown")), []);
  const project = join(makeBaseDir(), "layout");
  mkdirSync(project);
  writeFileSync(join(project, "t3.json"), JSON.stringify({ worktreeLayout: { create: "echo made", remove: "echo gone" } }));
  await chat.threads.create({ id: "layout", folder: project, title: "layout", model: { account: FAKE_ACCOUNT, model: "gpt-5.4" }, permissionMode: "full-access" });
  const commands = await chat.worktrees.layoutCommands(project);
  assert.deepEqual(commands, [
    { kind: "create", command: "echo made", approved: false },
    { kind: "remove", command: "echo gone", approved: false },
  ]);
  const approve = (command: string | null) => chat.worktrees.approveLayoutCommand({ folder: project, kind: "create", command });
  assert.equal((await approve("echo made"))[0]?.approved, true);
  assert.equal((await chat.worktrees.layoutCommands(project))[1]?.approved, false);
  assert.equal((await approve(null))[0]?.approved, false);
});

test("retrySetup makes the worktree of a failed turn again", async () => {
  const hook = join(folder, ".git", "hooks", "post-checkout");
  mkdirSync(join(folder, ".git", "hooks"), { recursive: true });
  writeFileSync(hook, "#!/bin/sh\nexit 1\n", { mode: 0o755 });
  await chat.threads.create({ id: "retry", folder, title: "Retry", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  // Schedules, agents and phones start a turn together with its worktree. Skynet's own screens do not.
  // The token has one session, so this connection takes the place of `chat`.
  await chat.close();
  const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  const shell = new Shell(connection);
  const turns = createTurns({ connection, shell });
  const until = async (find: () => Promise<boolean>, what: string) => {
    for (let wait = 0; wait < 200; wait++) {
      if (await find()) return;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.fail(`No ${what}`);
  };
  try {
    const { thread } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>("retry") });
    await connection.call(ORCHESTRATION.launchThread, {
      commandId: newCommandId(),
      threadId: thread.id,
      reuseExistingThread: true,
      projectId: thread.projectId,
      title: thread.title,
      modelSelection: thread.modelSelection,
      runtimeMode: thread.runtimeMode,
      interactionMode: thread.interactionMode,
      workspaceStrategy: { type: "worktree", baseRef: id("main") },
      initialMessage: { messageId: id("retry-1"), text: "hello", attachments: [] },
    });
    await until(async () => (await turns.recovery("retry")).retryTurnId !== null, "failed setup");
    rmSync(hook);
    await turns.retrySetup("retry", (await turns.recovery("retry")).retryTurnId!);
    await until(async () => (await connection.call(ORCHESTRATION.getThreadProjection, { threadId: thread.id })).runs.at(-1)?.status === "completed", "finished turn");
    assert.equal((await turns.recovery("retry")).retryTurnId, null);
  } finally {
    rmSync(hook, { force: true });
    shell.close();
    await connection.close();
  }
});
