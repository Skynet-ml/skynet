/** What a chat does with its folder: changes, Git actions, pull request links, files and media. The only remote is a local bare repository. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, type FolderBranch, type GitAction, type GitRunEvent, type GitStatus, type LinkedPullRequest, type LocalChat, type RepositoryGitStatus, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { adapterDir, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const ACCOUNT = "skynet_files";
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
let sidecar: Sidecar;
let chat: LocalChat;
let base: string;
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

before(async () => {
  base = makeBaseDir();
  const options = sidecarOptions(base);
  (options.initialSettings as { providerInstances: Record<string, unknown> }).providerInstances[ACCOUNT] = {
    driver: "acpRegistry", displayName: "Skynet file agent", enabled: true,
    config: { source: "local", commandPath: options.nodePath, commandArgs: [join(adapterDir, "fake/checkpoints-agent.ts")] },
  };
  sidecar = await startSidecar(options);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

/** A project with one commit, already on its bare remote, and a chat in it. */
async function project(name: string) {
  const folder = join(base, `${name} פרויקט`);
  const remote = join(base, `${name}.git`);
  mkdirSync(folder);
  git(base, "init", "-q", "--bare", "-b", "main", remote);
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
  git(folder, "remote", "add", "origin", remote);
  git(folder, "push", "-qu", "origin", "main");
  await chat.threads.create({ id: name, folder, title: name, model: { account: ACCOUNT, model: "default" }, permissionMode: "full-access" });
  return { folder, remote };
}

async function run(chatId: string, action: GitAction, extra: object = {}) {
  const events: GitRunEvent[] = [];
  await new Promise<void>((resolve, reject) => {
    chat.git.run({ chatId, action, ...extra }, (event) => {
      events.push(event);
      if (event.type === "done" || event.type === "failed") resolve();
    }).catch(reject);
  });
  return events;
}

/** Follows a stream until a value fits. */
function until<T>(open: (onChange: (value: T) => void, onError: (error: Error) => void) => () => void, fits: (value: T) => boolean): Promise<T> {
  return new Promise((resolve, reject) => {
    let last: T | undefined;
    const timer = setTimeout(() => (stop(), reject(new Error(`No match. Last: ${JSON.stringify(last)}`))), 20_000);
    const stop = open((value) => {
      last = value;
      if (!fits(value)) return;
      clearTimeout(timer);
      queueMicrotask(() => stop());
      resolve(value);
    }, reject);
  });
}
const status = (chatId: string, fits: (value: GitStatus) => boolean) => until<GitStatus>((change, error) => chat.git.watchStatus(chatId, change, error), fits);

test("the lines of an environment file stay in the engine, and their count goes out", async () => {
  const { folder } = await project("private");
  const view = watch(chat, "private");
  await chat.turns.send("private", { messageId: crypto.randomUUID(), text: "[[write:.env.local=hush]]" });
  await view.frame("turn_end", 0);
  view.stop();
  for (let round = 0; (await chat.checkpoints.list("private")).length < 2 && round < 100; round++) await new Promise((resolve) => setTimeout(resolve, 100));
  writeFileSync(join(folder, "a.txt"), "two\n");
  const turn = (await chat.changes.turns("private", { from: 0, to: 1 }))[0]!.patch;
  const all = await chat.checkpoints.diff("private", 0, 1);
  const working = (await chat.changes.preview("private", { source: "working-tree" })).patch;
  for (const patch of [turn, all, working]) {
    assert.match(patch, /^diff --git a\/\.env\.local b\/\.env\.local$/m);
    assert.match(patch, /^\+$/m);
    assert.doesNotMatch(patch, /hush/);
  }
  assert.match(working, /\+two/);
});

test("changes of one turn, the whole chat, the working tree, the branch and one commit", async () => {
  const { folder } = await project("changes");
  const view = watch(chat, "changes");
  for (const [index, text] of ["[[write:a.txt=two]]", "[[write:חדש.txt=new]]"].entries()) {
    await chat.turns.send("changes", { messageId: crypto.randomUUID(), text });
    await view.frame("turn_end", index);
  }
  view.stop();
  await chat.checkpoints.list("changes");
  for (let round = 0; (await chat.checkpoints.list("changes")).length < 3 && round < 100; round++) await new Promise((resolve) => setTimeout(resolve, 100));
  const patchOf = async (from: number, to: number) => {
    const found = await chat.changes.turns("changes", { from, to });
    assert.deepEqual(found.map((entry) => entry.folder), [""]);
    return found[0]!.patch;
  };
  const second = await patchOf(1, 2);
  assert.match(second, /\+new/);
  assert.doesNotMatch(second, /a\.txt/);
  const all = await patchOf(0, 2);
  assert.match(all, /-one\n/);
  assert.match(all, /\+new/);
  const working = await chat.changes.preview("changes", { source: "working-tree" });
  assert.match(working.patch, /\+two/);
  assert.match(working.patch, /\+new/, "a new file counts");
  assert.equal(working.truncated, false);
  const base = git(folder, "rev-parse", "HEAD").trim();
  assert.equal(working.commit, base);

  git(folder, "switch", "-qc", "work");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "my work");
  assert.equal((await chat.changes.preview("changes", { source: "working-tree" })).patch, "");
  const branch = await chat.changes.preview("changes", { source: "branch" });
  assert.match(branch.patch, /\+two/);
  assert.equal(branch.commit, base);
  const { commits } = await chat.changes.commits("changes");
  assert.deepEqual(commits.map((commit) => commit.subject), ["my work"]);
  assert.match((await chat.changes.preview("changes", { source: "commit", commitSha: commits[0]!.sha })).patch, /\+two/);
  await assert.rejects(chat.changes.preview("changes", { source: "commit" }), { code: "invalid" });

  writeFileSync(join(folder, "a.txt"), "three\n");
  const mine = await chat.changes.preview("changes", { source: "working-tree" });
  const file = { change: "edited", oldPath: "a.txt", path: "a.txt" } as const;
  assert.deepEqual(
    await chat.changes.fileContents("changes", { source: "working-tree", baseRef: mine.baseRef, headRef: mine.headRef, ...file }),
    { before: "two\n", after: "three\n" },
  );
  assert.deepEqual(
    await chat.changes.fileContents("changes", { source: "branch", baseRef: branch.baseRef, headRef: branch.headRef, ...file }),
    // Against a branch, T3 compares the files as they are now.
    { before: "one\n", after: "three\n" },
  );
  const secret = { source: "working-tree", baseRef: null, headRef: null, change: "edited", oldPath: "x/.env.local", path: "x/.env.local" } as const;
  await assert.rejects(chat.changes.fileContents("changes", secret), { code: "invalid" });
});

test("commit only the chosen files, push to the bare remote, and follow the status", async () => {
  const { folder, remote } = await project("commit");
  writeFileSync(join(folder, "a.txt"), "changed\n");
  writeFileSync(join(folder, "other.txt"), "stays\n");
  await status("commit", (value) => value.files.length === 2 && value.branch === "main" && value.hasRemote);
  await assert.rejects(run("commit", "commit", { message: "x", files: [] }), { code: "invalid" });
  const events = await run("commit", "commit_push", { message: "הודעה", files: ["a.txt"], expectedBranch: "main" });
  const done = events.at(-1)!;
  assert.ok(done.type === "done" && done.commit && done.pushed, JSON.stringify(events));
  assert.deepEqual(events.filter((event) => event.type === "phase").map((event) => event.type === "phase" && event.phase), ["commit", "push"]);
  assert.equal(git(remote, "log", "-1", "--format=%s", "main").trim(), "הודעה");
  assert.equal(git(folder, "log", "--format=%s").trim().split("\n").length, 2, "the action ran one time");
  assert.match(git(folder, "status", "--porcelain"), /\?\? other\.txt/);
  await status("commit", (value) => value.files.length === 1 && value.remote?.ahead === 0);
});

test("a refused push says so and keeps the commit; pull gets new work", async () => {
  const { folder, remote } = await project("refused");
  const clone = join(base, "clone");
  git(base, "clone", "-q", remote, clone);
  writeFileSync(join(clone, "b.txt"), "b\n");
  git(clone, "add", ".");
  git(clone, "commit", "-qm", "theirs");
  git(clone, "push", "-q");
  writeFileSync(join(folder, "a.txt"), "mine\n");
  const last = (await run("refused", "commit_push", { message: "mine" })).at(-1)!;
  assert.ok(last.type === "failed" && last.message, JSON.stringify(last));
  assert.equal(git(remote, "log", "-1", "--format=%s", "main").trim(), "theirs");
  assert.equal(git(folder, "log", "-1", "--format=%s").trim(), "mine");
  git(folder, "reset", "-q", "--hard", "HEAD~1");
  assert.equal(await chat.git.pull("refused"), true);
  assert.ok(existsSync(join(folder, "b.txt")));
  assert.equal(await chat.git.pull("refused"), false);
});

test("branches: create, switch, and refuse a wrong expected branch", async () => {
  const { folder } = await project("branches");
  await chat.git.createBranch("branches", "feat/חדש");
  assert.equal(git(folder, "branch", "--show-current").trim(), "feat/חדש");
  assert.equal(await chat.git.switchBranch("branches", "main"), "main");
  await assert.rejects(chat.git.switchBranch("branches", "no-such-branch"));
  writeFileSync(join(folder, "a.txt"), "x\n");
  const last = (await run("branches", "commit", { message: "x", expectedBranch: "feat/other" })).at(-1)!;
  assert.equal(last.type, "failed");
  const refs = await chat.worktrees.listRefs(folder);
  assert.equal(refs.find((ref) => ref.name === "main")?.isDefault, true);
});

test("link, watch and unlink a pull request by its address", async () => {
  await project("links");
  const links = (fits: (value: ReadonlyArray<LinkedPullRequest>) => boolean) =>
    until<ReadonlyArray<LinkedPullRequest>>((change, error) => chat.pullRequests.watchLinks("links", change, error), fits);
  const url = "https://github.example.invalid/Owner/Repo/pull/7";
  await assert.rejects(chat.pullRequests.link("links", "https://example.invalid/not-one"), { code: "invalid" });
  await assert.rejects(chat.pullRequests.link("links", "javascript:alert(1)//a/b/pull/1"), { code: "invalid" });
  await chat.pullRequests.link("links", `${url}/files?w=1`);
  const [link] = await links((value) => value.length === 1);
  assert.equal(link!.number, 7);
  assert.equal(link!.watching, false);
  // T3 did not read this one yet: no checks, and the ranks of an open pull request.
  assert.deepEqual([link!.current, link!.checks, link!.blockedRank, link!.readyRank, link!.depth, link!.stackSize], [true, null, 4, 2, 0, null]);
  assert.deepEqual((await chat.threads.list()).find((entry) => entry.id === "links")?.pull, { number: 7, title: null, state: "open", others: 0, layers: null });
  await chat.pullRequests.setWatching("links", link!.url, true);
  await links((value) => value[0]?.watching === true);
  await chat.pullRequests.setWatching("links", link!.url, false);
  await chat.pullRequests.unlink("links", link!.url);
  await links((value) => value.length === 0);
  await assert.rejects(chat.pullRequests.unlink("links", url), { code: "not_found" });
});

test("files: list, find, search in the text, read, save, and never over a newer text", async () => {
  const { folder } = await project("files");
  mkdirSync(join(folder, "src"));
  writeFileSync(join(folder, "src/קוד.ts"), "const שלום = 1;\nconst x = 2;\n");
  assert.ok((await chat.files.list("files")).entries.some((entry) => entry.path === "src/קוד.ts"));
  assert.deepEqual((await chat.files.list("files", "src")).entries.map((entry) => entry.path), ["src/קוד.ts"]);
  const { matches } = await chat.files.searchText("files", { query: "שלום" });
  assert.deepEqual(matches.map(({ path, line }) => [path, line]), [["src/קוד.ts", 1]]);
  const { text, revision } = await chat.files.read("files", "src/קוד.ts");
  assert.ok(revision);
  const saved = await chat.files.save("files", { path: "src/קוד.ts", text: `${text}// end\n`, revision });
  assert.equal(readFileSync(join(folder, "src/קוד.ts"), "utf8"), `${text}// end\n`);
  writeFileSync(join(folder, "src/קוד.ts"), "newer\n");
  await assert.rejects(chat.files.save("files", { path: "src/קוד.ts", text: "old\n", revision: saved.revision }));
  assert.equal(readFileSync(join(folder, "src/קוד.ts"), "utf8"), "newer\n");
  // Skynet's file view knows a binary file by this reason.
  writeFileSync(join(folder, "data.bin"), Buffer.from([0, 1, 2, 0]));
  await assert.rejects(chat.files.read("files", "data.bin"), { reason: "binary_file" });
  await assert.rejects(chat.files.save("files", { path: "../out.txt", text: "x", revision }));
  assert.equal(existsSync(join(base, "out.txt")), false);
});

test("files: a link finds the file that it means, and a path that exists opens as written", async () => {
  const { folder } = await project("links-own");
  const other = await project("links-other");
  for (const [root, path] of [[folder, "packages/cloud/src/http.ts"], [folder, "src/one.ts"], [folder, "lib/src/one.ts"], [folder, "a/twice/x.ts"], [folder, "b/twice/x.ts"], [other.folder, "docs/far.md"]] as const) {
    mkdirSync(join(root, path, ".."), { recursive: true });
    writeFileSync(join(root, path), "1\n");
  }
  const locate = (path: string) => chat.files.locate("links-own", path);
  // T3 reads the files of a folder a moment after they change.
  for (let i = 0; i < 100 && !(await locate("cloud/src/http.ts")); i += 1) await new Promise((resolve) => setTimeout(resolve, 50));
  assert.deepEqual(await locate("cloud/src/http.ts"), { folder, path: "packages/cloud/src/http.ts" });
  assert.deepEqual(await locate("http.ts"), { folder, path: "packages/cloud/src/http.ts" });
  assert.equal(await locate("src/one.ts"), null, "the path as written exists, also when another file ends with it");
  assert.equal(await locate("twice/x.ts"), null, "two files fit");
  assert.equal(await locate("no/such.ts"), null);
  assert.equal(await locate("./cloud/src/http.ts"), null, "a path from the folder is exact");
  for (let i = 0; i < 100 && !(await locate("docs/far.md")); i += 1) await new Promise((resolve) => setTimeout(resolve, 50));
  assert.deepEqual(await locate("docs/far.md"), { folder: other.folder, path: "docs/far.md" });
});

test("files: what Git ignores shows on its own level, and a search finds the files outside ignored folders", async () => {
  const { folder } = await project("ignored");
  writeFileSync(join(folder, ".gitignore"), "build/\n*.log\n");
  mkdirSync(join(folder, "src"));
  mkdirSync(join(folder, "build/deep"), { recursive: true });
  for (const path of ["src/run.log", "src/app.ts", "build/out.js", "build/deep/x.js"]) writeFileSync(join(folder, path), "x\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "source");
  const level = async (directory: string) =>
    (await chat.files.list("ignored", directory)).entries.filter((entry) => entry.ignored).map(({ path, kind }) => [path, kind]);
  assert.deepEqual(await level(""), [["build", "directory"]]);
  assert.deepEqual(await level("src"), [["src/run.log", "file"]]);
  assert.deepEqual((await level("build")).sort(), [["build/deep", "directory"], ["build/out.js", "file"]]);
  assert.ok((await chat.files.list("ignored")).entries.every((entry) => !entry.ignored && !entry.path.startsWith("build")));
  assert.deepEqual(await chat.files.listIgnored("ignored", "RUN"), { paths: ["src/run.log"], truncated: false });
  assert.deepEqual(await chat.files.listIgnored("ignored", "out"), { paths: [], truncated: false });
});

test("media: an image of the folder and a sent attachment come back as bytes", async () => {
  const { folder } = await project("media");
  writeFileSync(join(folder, "תמונה.png"), PNG);
  const image = await chat.media.readFile("media", join(folder, "תמונה.png"));
  assert.equal(image.mimeType, "image/png");
  assert.deepEqual(Buffer.from(image.base64, "base64"), PNG);
  await assert.rejects(chat.media.readFile("media", join(folder, "no.png")));
  const view = watch(chat, "media");
  await chat.turns.send("media", { messageId: "media-1", text: "hi", attachments: [{ name: "p.png", mimeType: "image/png", data: PNG }] });
  await view.frame("turn_end", 0);
  view.stop();
  const [attachment] = await chat.media.attachments("media");
  assert.equal(attachment!.messageId, "media-1");
  assert.deepEqual(Buffer.from((await chat.media.readAttachment(attachment!)).base64, "base64"), PNG);
});

test("a nested repository and a submodule: their changes, commits and files of a turn", async () => {
  const { folder } = await project("nested");
  const module = join(base, "module.git");
  git(base, "clone", "-q", "--bare", folder, module);
  git(folder, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", module, "libs/module");
  git(folder, "commit", "-qm", "module");
  const own = join(folder, "own");
  git(folder, "init", "-q", "-b", "main", own);
  writeFileSync(join(own, "b.txt"), "one\n");
  git(own, "add", ".");
  git(own, "commit", "-qm", "base of own");
  git(own, "switch", "-qc", "work");
  git(own, "commit", "-q", "--allow-empty", "-m", "in own");
  assert.deepEqual(await chat.changes.repositories("nested"), ["libs/module", "own"]);

  const view = watch(chat, "nested");
  await chat.turns.send("nested", { messageId: crypto.randomUUID(), text: "[[write:own/b.txt=two]] [[write:libs/module/a.txt=three]]" });
  await view.frame("turn_end", 0);
  view.stop();
  for (const [repository, text] of [["own", /\+two/], ["libs/module", /\+three/]] as const) {
    assert.match((await chat.changes.preview("nested", { source: "working-tree", repository })).patch, text);
  }
  for (let round = 0; (await chat.checkpoints.list("nested")).length < 2 && round < 100; round++) await new Promise((resolve) => setTimeout(resolve, 100));
  const folders = (await chat.changes.turns("nested", { from: 0, to: 1 })).map((entry) => entry.folder);
  assert.deepEqual(folders.toSorted(), ["libs/module", "own"]);

  const [commit] = (await chat.changes.commits("nested", "main", "own")).commits;
  assert.equal(commit?.subject, "in own");
  assert.equal((await chat.changes.preview("nested", { source: "commit", commitSha: commit.sha, repository: "own" })).patch, "");
  await assert.rejects(chat.changes.preview("nested", { source: "working-tree", repository: "../module.git" }), { code: "not_found" });
});

test("one stream follows every repository of the folder, and a commit runs in the chosen one", async () => {
  const { folder } = await project("many");
  const module = join(base, "many-module.git");
  git(base, "clone", "-q", "--bare", folder, module);
  git(folder, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", module, "libs/module");
  git(folder, "commit", "-qm", "module");
  let seen: readonly RepositoryGitStatus[] = [];
  const errors: Error[] = [];
  const stop = chat.git.watchRepositories("many", (value) => (seen = value), (error) => errors.push(error));
  const reaches = async (what: string, fits: () => boolean) => {
    for (let round = 0; !fits() && round < 200; round++) await new Promise((resolve) => setTimeout(resolve, 100));
    assert.ok(fits(), `${what}: ${JSON.stringify(seen)}`);
  };
  const paths = () => seen.map(({ path, submodule }) => `${path}:${submodule}`).join(" ");
  await reaches("the main folder and its submodule", () => paths() === ":false libs/module:true");
  assert.deepEqual(seen.map(({ name }) => name), [basename(folder), "module"]);

  // A repository that comes later joins the list.
  const own = join(folder, "own חדש");
  git(folder, "init", "-q", "-b", "main", own);
  const turn = async (text: string) => {
    const view = watch(chat, "many");
    await chat.turns.send("many", { messageId: crypto.randomUUID(), text });
    await view.frame("turn_end", turns++);
    view.stop();
  };
  let turns = 0;
  await turn("[[write:a.txt=main]]");
  await reaches("the new repository", () => paths() === ":false libs/module:true own חדש:false");
  await turn("[[write:libs/module/b.txt=b]]");
  await reaches("the files of a turn in the submodule", () => seen[1]?.status.files.some((file) => file.path === "b.txt") === true);

  const inModule = join(folder, "libs/module");
  git(inModule, "config", "user.name", "t");
  git(inModule, "config", "user.email", "t@example.invalid");
  const before = git(folder, "rev-parse", "HEAD");
  writeFileSync(join(inModule, "a.txt"), "changed\n");
  await until<GitStatus>((change, error) => chat.git.watchStatus("many", change, error, "libs/module"), (value) => value.files.some((file) => file.path === "a.txt"));
  const events = await run("many", "commit", { repository: "libs/module", message: "in the module", files: ["a.txt"] });
  assert.equal(events.at(-1)!.type, "done", JSON.stringify(events));
  assert.equal(git(inModule, "log", "-1", "--format=%s").trim(), "in the module");
  assert.equal(git(folder, "rev-parse", "HEAD"), before, "the main repository did not commit");
  await reaches("the main repository sees the new commit of the submodule", () => seen[0]?.status.files.some((file) => file.path === "libs/module") === true && seen[1]?.status.files.length === 1);
  stop();
  assert.deepEqual(errors, []);

  for (const repository of ["../many-module.git", "/", "libs", "own חדש/.."]) {
    await assert.rejects(run("many", "commit", { repository, message: "x" }), { code: "not_found" });
    await assert.rejects(until<GitStatus>((change, error) => chat.git.watchStatus("many", change, error, repository), () => true), { code: "not_found" });
  }
});

test("a chat moves to another worktree and back, but not while it works or to a foreign folder", async () => {
  const { folder } = await project("move");
  const { folder: foreign } = await project("foreign");
  const { path } = await chat.worktrees.create({ folder, baseRef: "main", branch: "side" });
  const place = () => chat.threads.list().then((threads) => threads.find((thread) => thread.id === "move")!);
  const reaches = async (value: string) => {
    for (let round = 0; (await place()).status !== value && round < 50; round++) await new Promise((resolve) => setTimeout(resolve, 50));
  };
  await chat.worktrees.move("move", path);
  assert.equal((await place()).worktreePath, path);
  const view = watch(chat, "move");
  await chat.turns.send("move", { messageId: crypto.randomUUID(), text: "[[write:c.txt=here]]" });
  await view.frame("turn_end", 0);
  assert.equal(existsSync(join(path, "c.txt")) && !existsSync(join(folder, "c.txt")), true, "the next turn works in the new place");
  await assert.rejects(chat.worktrees.move("move", foreign), { reason: "not_a_worktree" });
  await reaches("idle"); // The status of a chat changes a moment after the last frame of its turn.
  await chat.turns.send("move", { messageId: crypto.randomUUID(), text: "[[sleep:2000]]" });
  await reaches("running");
  await assert.rejects(chat.worktrees.move("move", folder), { reason: "running" });
  await view.frame("turn_end", 1);
  view.stop();
  await reaches("idle");
  await chat.worktrees.move("move", folder);
  assert.equal((await place()).worktreePath, null);
});

test("fast checkout of new worktrees goes on and off", async () => {
  assert.equal(await chat.worktrees.fastCheckout(), false);
  assert.equal(await chat.worktrees.fastCheckout(true), true);
  const { folder } = await project("fast");
  const { path } = await chat.worktrees.create({ folder, baseRef: "main", branch: "quick" });
  assert.equal(readFileSync(join(path, "a.txt"), "utf8"), "one\n");
  assert.equal(await chat.worktrees.fastCheckout(false), false);
});

test("the branch of a folder follows a checkout that somebody does outside", async () => {
  const { folder } = await project("branch");
  const seen: FolderBranch[] = [];
  const stop = chat.git.watchBranch(folder, (branch) => seen.push(branch), assert.ifError);
  const shows = async (fits: (branch: FolderBranch) => boolean, what: string) => {
    for (let tries = 0; tries < 100 && !(seen.length && fits(seen.at(-1)!)); tries++) await sleep(100);
    assert.ok(seen.length && fits(seen.at(-1)!), `${what}: ${JSON.stringify(seen)}`);
  };
  await shows(({ isRepository, name }) => isRepository && name === "main", "the branch of now");
  git(folder, "checkout", "-qb", "other");
  await chat.git.refreshBranch(folder);
  await shows(({ name }) => name === "other", "the new branch");
  stop();
});

test("a folder without Git has no branch", async () => {
  const folder = join(base, "plain");
  mkdirSync(folder);
  assert.deepEqual(await until<FolderBranch>((change, error) => chat.git.watchBranch(folder, change, error), () => true), { isRepository: false, name: null });
});

test("the folder list shows the folders of this computer, and no file", async () => {
  const top = join(base, "browse");
  mkdirSync(join(top, "one", "deep"), { recursive: true });
  writeFileSync(join(top, "file.txt"), "x");
  assert.deepEqual(await chat.files.browse(top), { path: top, parent: base, folders: [{ name: "one", path: join(top, "one") }] });
  assert.equal((await chat.files.browse("/")).parent, null);
  await assert.rejects(chat.files.browse(join(top, "gone")), { code: "refused" });
  await assert.rejects(chat.files.browse("a\0b"), { code: "invalid" });
});
