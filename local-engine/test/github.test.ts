/** Pull requests with a fake `gh`, a fake GitHub on a Unix socket and local bare repositories, and a Git action that loses its connection. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { connect, createServer, type Socket } from "node:net";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeGitHub } from "../fake/github.ts";
import { openLocalChat, type GitRunEvent, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let base: string;
let github: Awaited<ReturnType<typeof startFakeGitHub>>;
let sidecar: Sidecar;
let chat: LocalChat;
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

before(async () => {
  base = makeBaseDir();
  github = await startFakeGitHub(base, sidecarOptions(base));
  sidecar = await startSidecar(github.options);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  github?.stop();
});

/** A project whose remote has a GitHub address, but is a local bare repository. */
async function project(name: string) {
  const folder = join(base, name);
  const remote = join(github.repositories, "acme", `${name}.git`);
  mkdirSync(folder);
  git(base, "init", "-q", "--bare", "-b", "main", remote);
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
  git(folder, "push", "-q", remote, "main");
  git(folder, "remote", "add", "origin", `git@github.com:acme/${name}.git`);
  git(folder, "update-ref", "refs/remotes/origin/main", "main");
  await chat.threads.create({ id: name, folder, title: name, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
  return { folder, remote };
}

test("commit, push and create a pull request, then find it and prepare a worktree and the folder for it", async () => {
  const { folder, remote } = await project("demo");
  git(folder, "switch", "-qc", "feature");
  writeFileSync(join(folder, "a.txt"), "two\n");
  const events: GitRunEvent[] = [];
  await new Promise<void>((resolve, reject) => {
    chat.git.run({ chatId: "demo", action: "commit_push_pr", message: "My change" }, (event) => {
      events.push(event);
      if (event.type === "done" || event.type === "failed") resolve();
    }).catch(reject);
  });
  const done = events.at(-1)!;
  assert.ok(done.type === "done", JSON.stringify([events, github.unknown, github.requests]));
  assert.deepEqual([done.pushed, done.pullRequest], [true, { url: "https://github.com/acme/demo/pull/100", number: 100, created: true }]);
  assert.deepEqual(github.pulls.map(({ head, base: target }) => [head, target]), [["feature", "main"]]);
  assert.equal(git(remote, "log", "-1", "--format=%s", "feature").trim(), "My change");

  const found = await chat.pullRequests.resolve(folder, "https://github.com/acme/demo/pull/100");
  assert.equal(found.number, 100, JSON.stringify(found));

  git(folder, "switch", "-q", "main");
  git(folder, "branch", "-qD", "feature");
  git(remote, "update-ref", "refs/pull/100/head", "feature");
  github.pulls[0]!.commit = git(remote, "rev-parse", "feature").trim();
  const place = await chat.pullRequests.prepare({ folder, reference: "100", workspace: "new-worktree" });
  assert.ok(place.worktreePath && existsSync(place.worktreePath), JSON.stringify(place));
  assert.equal(readFileSync(join(place.worktreePath, "a.txt"), "utf8"), "two\n");
  assert.equal(git(folder, "branch", "--show-current").trim(), "main", "the project folder stays");
  await chat.worktrees.remove({ folder, path: place.worktreePath, force: false });
  const here = await chat.pullRequests.prepare({ folder, reference: "100", workspace: "folder" });
  assert.equal(here.worktreePath, null);
  assert.equal(here.onHead, true);
  assert.equal(git(folder, "branch", "--show-current").trim(), here.branch);
});

test("a Git action that loses its connection says so, and never runs a second time", async () => {
  const { folder } = await project("lost");
  const ran = join(folder, ".git", "ran");
  const hook = join(folder, ".git", "hooks", "pre-commit");
  writeFileSync(hook, `#!/bin/sh\necho ran >> "${ran}"\nsleep 2\n`);
  chmodSync(hook, 0o755);
  writeFileSync(join(folder, "a.txt"), "two\n");

  const sockets = new Set<Socket>();
  const proxy = createServer((socket) => {
    const server = connect(sidecar.port, "127.0.0.1");
    for (const side of [socket, server]) {
      sockets.add(side);
      side.on("error", () => {}).on("close", () => (sockets.delete(side), socket.destroy(), server.destroy()));
    }
    socket.pipe(server).pipe(socket);
  });
  await new Promise<void>((resolve) => proxy.listen(0, "127.0.0.1", resolve));
  const { port } = proxy.address() as { port: number };
  const second = await openLocalChat({ httpBaseUrl: `http://127.0.0.1:${port}`, credential: sidecar.bootstrapToken });
  try {
    const events: GitRunEvent[] = [];
    const over = new Promise<void>((resolve, reject) => {
      second.git.run({ chatId: "lost", action: "commit", message: "one time" }, (event) => {
        events.push(event);
        if (event.type === "done" || event.type === "failed") resolve();
      }).catch(reject);
    });
    for (let round = 0; !existsSync(ran) && round < 100; round++) await new Promise((resolve) => setTimeout(resolve, 50));
    for (const socket of sockets) socket.destroy();
    await over;
    const last = events.at(-1)!;
    assert.ok(last.type === "failed" && /connection ended/.test(last.message), JSON.stringify(events));
    // Longer than the hook, so that a second action could show itself.
    await new Promise((resolve) => setTimeout(resolve, 4_000));
    assert.equal(readFileSync(ran, "utf8"), "ran\n");
    assert.ok(git(folder, "log", "--format=%s").trim().split("\n").length <= 2);
    assert.equal(events.filter((event) => event.type === "failed" || event.type === "done").length, 1);
  } finally {
    await second.close();
    proxy.close();
  }
});
