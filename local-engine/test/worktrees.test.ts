/** Git worktrees: create, list, remove, and the progress of a new one. Paths have spaces and Hebrew letters. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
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
  const phases: { phase: string; error: string | null }[] = [];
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
  assert.deepEqual(phases.at(-1), { phase: "done", error: null });
});
