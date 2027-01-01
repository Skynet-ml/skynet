/** Projects against the real T3 server: clones of a local repository, more repositories, the command of a done chat, and the model of a new chat. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type RepositoryClone, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let base: string;
let stopWatch = () => {};
let clones: readonly RepositoryClone[] = [];
const model = { account: FAKE_ACCOUNT, model: "default" };
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

function repository(name: string): string {
  const folder = join(base, name);
  mkdirSync(folder, { recursive: true });
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), `${name}\n`);
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
  return folder;
}

async function until<T>(read: () => T | undefined | false | Promise<T | undefined | false>, what: string): Promise<T> {
  for (let tries = 0; tries < 200; tries++) {
    const value = await read();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`No ${what}: ${JSON.stringify(clones)}`);
}

const cloneAt = (id: string, phase: RepositoryClone["phase"]) => until(() => clones.find((clone) => clone.id === id && clone.phase === phase), `${phase} clone`);

before(async () => {
  base = makeBaseDir();
  const options = sidecarOptions(base);
  // The sandbox blocks the git of Xcode in /Applications. This one runs.
  sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  stopWatch = chat.projects.watchClones((all) => (clones = all), (error) => { throw error; });
});
after(async () => {
  stopWatch();
  await chat?.close();
  await sidecar?.stop();
});

test("a clone lands below the picked folder, and T3 refuses a folder with files", async () => {
  const url = `file://${repository("source")}`;
  const folder = join(base, "clones");
  assert.equal(await chat.projects.cloneFolder({ folder, url }), join(folder, "source"));
  const started = await chat.projects.clone({ folder, url, name: "העותק" });
  assert.equal(started.folder, join(folder, "העותק"));
  assert.equal((await cloneAt(started.id, "done")).folder, started.folder);
  assert.equal(readFileSync(join(started.folder, "a.txt"), "utf8"), "source\n");
  await assert.rejects(chat.projects.clone({ folder, url, name: "העותק" }));
  assert.ok(existsSync(join(started.folder, "a.txt")));
  await assert.rejects(chat.projects.removeClone(started.id), { code: "invalid" }, "a clone that ended well stays");
});

test("a clone never leaves the picked folder, and an address is never an option of Git", async () => {
  const folder = join(base, "clones");
  for (const name of ["../out", "/etc", "a/../../b", "a//b", ".", ""]) await assert.rejects(chat.projects.clone({ folder, url: "https://host.invalid/o/r", name }), { code: "invalid" }, name);
  await assert.rejects(chat.projects.clone({ folder, url: "--upload-pack=x" }), { code: "invalid" });
  await assert.rejects(chat.projects.clone({ folder: "relative", url: "https://host.invalid/o/r" }), { code: "invalid" });
  await assert.rejects(chat.projects.lookupRepository({ service: "../x", repository: "o/r" }), { code: "invalid" });
});

test("a failed clone says why, starts again, and leaves the list", async () => {
  const folder = join(base, "clones");
  const later = join(base, "later");
  const { id, folder: made } = await chat.projects.clone({ folder, url: `file://${later}`, name: "late" });
  assert.ok((await cloneAt(id, "failed")).error);
  assert.equal(await chat.projects.cancelClone(id), false);
  await chat.projects.removeClone(id);
  await until(() => !clones.some((clone) => clone.id === id), "empty list");
  assert.ok(!existsSync(made) || readdirSync(made).length === 0);

  const again = await chat.projects.clone({ folder, url: `file://${later}`, name: "late" });
  await cloneAt(again.id, "failed");
  repository("later");
  assert.equal(await chat.projects.retryClone(again.id), true);
  await cloneAt(again.id, "done");
  assert.ok(existsSync(join(again.folder, "a.txt")));
});

test("the clone settings change one at a time", async () => {
  assert.deepEqual(await chat.projects.changeCloneSettings({ folder: base }), { folder: base, byOwner: false });
  assert.deepEqual(await chat.projects.changeCloneSettings({ byOwner: true }), { folder: base, byOwner: true });
  assert.equal(await chat.projects.cloneFolder({ folder: base, url: "https://host.invalid/owner/repo.git" }), join(base, "host.invalid/owner/repo"));
  assert.deepEqual(await chat.projects.changeCloneSettings({ byOwner: false }), { folder: base, byOwner: false });
  const spaced = join(base, "spaced");
  assert.deepEqual(await chat.projects.changeCloneSettings({ folder: ` ${spaced} ` }), { folder: spaced, byOwner: false });
  await assert.rejects(chat.projects.changeCloneSettings({ folder: "relative" }), { code: "invalid" });
});

test("a project tracks more repositories, and a worktree chat gets them", async () => {
  const folder = repository("main project");
  const [one, two] = [repository("one"), repository("שתיים")];
  assert.deepEqual(await chat.projects.repositories(folder), []);
  assert.deepEqual(await chat.projects.addRepository(folder, `${one}/`), [{ name: "one", path: one, state: "git", found: false, hasCommits: true }]);
  await chat.threads.create({ id: "wide", folder, title: "Wide", model, permissionMode: "approval-required", workspace: { type: "new-worktree", baseRef: "main", branch: "wide" } });
  assert.equal((await chat.projects.addRepository(folder, two)).length, 2);
  await until(async () => (await chat.projects.addableToWorktree("wide").catch(() => [])).length === 1, "worktree");
  assert.deepEqual(await chat.projects.addableToWorktree("wide"), [{ name: "שתיים", path: two }]);
  await assert.rejects(chat.projects.addToWorktree("wide", one), { code: "invalid" });
  await chat.projects.addToWorktree("wide", two);
  assert.deepEqual(await chat.projects.addableToWorktree("wide"), []);
  assert.match(git(two, "worktree", "list"), /wide/);
  assert.deepEqual((await chat.projects.removeRepository(folder, one)).map((entry) => entry.path), [two]);
  assert.ok(existsSync(join(one, "a.txt")), "only the list changes");
});

test("a worktree chat gets only the repositories that the user kept", async () => {
  const folder = repository("picked project");
  const [kept, left] = [repository("kept"), repository("left")];
  await chat.projects.addRepository(folder, kept);
  await chat.projects.addRepository(folder, left);
  await chat.threads.create({ id: "picked", folder, title: "Picked", model, permissionMode: "approval-required", workspace: { type: "new-worktree", baseRef: "main", branch: "picked", repositories: [kept] } });
  await until(async () => (await chat.projects.addableToWorktree("picked").catch(() => [])).length > 0, "worktree");
  assert.deepEqual(await chat.projects.addableToWorktree("picked"), [{ name: "left", path: left }]);
});

test("a workspace file suggests its folders until the project has them", async () => {
  const folder = repository("with workspace file");
  const other = repository("other");
  writeFileSync(join(folder, "all.code-workspace"), JSON.stringify({ folders: [{ path: "." }, { path: "../other" }] }));
  assert.deepEqual(await chat.projects.suggestedRepositories(folder), [{ name: "other", path: other }]);
  await chat.projects.addRepository(folder, other);
  assert.deepEqual(await chat.projects.suggestedRepositories(folder), []);
});

test("the saved command runs when a worktree chat is done: the project's own one, or the one of all projects", async () => {
  const folder = repository("settles");
  const action = (name: string) => ({ id: name, name, command: `echo ${name} > "${join(base, name)}.txt"` });
  const done = async (id: string) => {
    await chat.threads.create({ id, folder, title: id, model, permissionMode: "approval-required", workspace: { type: "new-worktree", baseRef: "main", branch: id } });
    await until(async () => (await chat.threads.get(id)).chat.worktreePath, "worktree");
    await chat.organise.setDone(id, true);
  };
  await chat.projects.setSettleAction({ action: action("everywhere") });
  assert.deepEqual(await chat.projects.settleActions(folder), { project: null, everywhere: action("everywhere") });
  await done("settle-1");
  await until(() => existsSync(join(base, "everywhere.txt")), "general command");

  await chat.projects.setSettleAction({ folder, action: action("own") });
  assert.deepEqual(await chat.projects.settleActions(folder), { project: action("own"), everywhere: action("everywhere") });
  await done("settle-2");
  await until(() => existsSync(join(base, "own.txt")), "own command");

  await chat.projects.setSettleAction({ folder, action: null });
  assert.equal((await chat.projects.settleActions(folder)).project, null);
  await chat.projects.setSettleAction({ action: null });
  assert.deepEqual(await chat.projects.settleActions(folder), { project: null, everywhere: null });
  await assert.rejects(chat.projects.setSettleAction({ action: { ...action("x"), id: "A".repeat(32) } }), { code: "invalid" });
});

test("the setup command runs in a new worktree, beside the command for the end of a chat", async () => {
  const folder = repository("prepares");
  const other = repository("prepares-too");
  const action = (name: string) => ({ id: "shared", name, command: `echo ${name} >> "${join(base, name)}.txt"` });
  const made = async (id: string, where: string) => {
    await chat.threads.create({ id, folder: where, title: id, model, permissionMode: "approval-required", workspace: { type: "new-worktree", baseRef: "main", branch: id } });
    await until(async () => (await chat.threads.get(id)).chat.worktreePath, "worktree");
  };
  await Promise.all([
    chat.projects.setSettleAction({ action: action("setup-end") }),
    chat.projects.setSetupAction({ action: { ...action("setup-all"), waits: true } }),
  ]);
  const { everywhere } = await chat.projects.setupActions(folder);
  assert.deepEqual([everywhere?.command, everywhere?.waits], [action("setup-all").command, true]);
  assert.equal((await chat.projects.settleActions(folder)).everywhere?.command, action("setup-end").command);
  await made("setup-1", other);
  await until(() => existsSync(join(base, "setup-all.txt")), "general setup");

  await chat.projects.setSetupAction({ folder, action: { ...action("setup-own"), id: "own", waits: false } });
  assert.deepEqual((await chat.projects.setupActions(folder)).project, { ...action("setup-own"), id: "own", waits: false });
  assert.equal((await chat.projects.settleActions(folder)).project, null, "the general command in the list of the project is not its own");
  await made("setup-2", folder);
  await until(() => existsSync(join(base, "setup-own.txt")), "own setup");
  await chat.organise.setDone("setup-2", true);
  await until(() => existsSync(join(base, "setup-end.txt")), "the general command for the end still runs");

  await chat.projects.setSettleAction({ folder, action: { ...action("setup-own-end"), id: "own-end" } });
  await chat.projects.setSetupAction({ folder, action: null });
  assert.equal((await chat.projects.setupActions(folder)).project, null);
  assert.equal((await chat.projects.settleActions(folder)).project?.id, "own-end");
  const before = readFileSync(join(base, "setup-all.txt"), "utf8");
  await made("setup-3", folder);
  await until(() => readFileSync(join(base, "setup-all.txt"), "utf8") !== before, "the project uses the general setup again");
  await assert.rejects(chat.projects.setSetupAction({ action: { ...action("x"), id: "A", waits: true } }), { code: "invalid" });
  for (const where of [{ folder }, {}]) {
    await chat.projects.setSettleAction({ ...where, action: null });
    await chat.projects.setSetupAction({ ...where, action: null });
  }
  assert.deepEqual(await chat.projects.setupActions(folder), { project: null, everywhere: null });
});

test("a new general command replaces the copy of the old one in the list of a project", async () => {
  const folder = repository("copies");
  const action = (name: string) => ({ id: "shared", name, command: `echo ${name}` });
  const general = (name: string) => chat.projects.setSetupAction({ action: { ...action(name), waits: true } });
  const commands = async () => {
    const [setup, settle] = [await chat.projects.setupActions(folder), await chat.projects.settleActions(folder)];
    return [setup.project?.name, setup.everywhere?.name, settle.project?.name, settle.everywhere?.name];
  };
  await general("old");
  await chat.projects.setSettleAction({ folder, action: { ...action("end"), id: "own-end" } });
  await general("new");
  assert.deepEqual(await commands(), [undefined, "new", "end", undefined]);
  await chat.projects.setSetupAction({ action: null });
  assert.deepEqual(await commands(), [undefined, undefined, "end", undefined]);
  // Also a first general command reaches a project that has a list.
  await general("first");
  assert.deepEqual(await commands(), [undefined, "first", "end", undefined]);

  // The project's own command stays as it is.
  await chat.projects.setSetupAction({ folder, action: { ...action("own"), id: "own", waits: false } });
  await general("newer");
  assert.deepEqual(await commands(), ["own", "newer", "end", undefined]);
  for (const where of [{ folder }, {}]) {
    await chat.projects.setSettleAction({ ...where, action: null });
    await chat.projects.setSetupAction({ ...where, action: null });
  }
});

test("a project has its own model for a new chat, beside its other settings", async () => {
  const folder = repository("modelled");
  assert.equal(await chat.projects.defaultModel(folder), null);
  await chat.projectRules.change(folder, { set: { autoPull: true, removeAgentCredits: true } });
  await chat.projects.setDefaultModel({ folder, model });
  assert.deepEqual(await chat.projects.defaultModel(folder), model);
  assert.equal((await chat.models.preferences()).defaultModel, null);
  await chat.projects.setDefaultModel({ folder, model: null });
  assert.equal(await chat.projects.defaultModel(folder), null);
  const { rules, own } = await chat.projectRules.get(folder);
  assert.deepEqual([rules.autoPull, rules.removeAgentCredits, [...own].sort()], [true, true, ["autoPull", "removeAgentCredits"]]);
});
