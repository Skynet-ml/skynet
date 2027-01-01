/** Two fake engines on this computer. One copies a project to the other: Git clones from a fake server on 127.0.0.1, and ignored files go over the link. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { connect, createServer as createTcpServer, type AddressInfo, type Server as TcpServer, type Socket } from "node:net";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, startSidecar, type LocalChat, type ProjectCopy, type Sidecar } from "../src/index.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const SECRET = "KEY=made-up-value";
const sidecars: Sidecar[] = [];
const chats: LocalChat[] = [];
let server: Server;
let port = 0;
let base: string;
let thereBase: string;
let environmentId: string;
let copies: readonly ProjectCopy[] = [];
let history: string[] = [];
/** The server answers only when this is over. */
let gate: Promise<void> = Promise.resolve();
let refuse = false;
/** The way to the other computer. It can be away. */
let way: TcpServer;
let away = false;
/** A way that is slow to answer opens only when this is over. */
let slow: Promise<void> | undefined;
const sockets = new Set<Socket>();

async function until<T>(read: () => T | undefined | false, what: string): Promise<T> {
  for (let tries = 0; tries < 300; tries++) {
    const value = read();
    if (value) return value;
    await sleep(100);
  }
  assert.fail(`No ${what}: ${JSON.stringify(copies)}`);
}

const git = (cwd: string, ...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });
function goAway() {
  away = true;
  for (const socket of sockets) socket.destroy();
}
/** The sandbox blocks the git of Xcode in /Applications. This one runs. */
async function startComputer(folder: string) {
  const options = sidecarOptions(folder);
  const sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
  return { sidecar, chat: await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }) };
}
/** T3 forgets each clone when it starts again. */
async function restartThere() {
  await chats[1]!.close();
  await sidecars[1]!.stop();
  const { sidecar, chat } = await startComputer(thereBase);
  sidecars[1] = sidecar;
  chats[1] = chat;
}
/** The server holds each clone until the returned call. */
function holdClones() {
  let open = () => {};
  gate = new Promise((resolve) => (open = resolve));
  return () => open();
}
/** The other computer's own list follows a moment later. */
async function showsFolder(chat: LocalChat, folder: string, shown: boolean) {
  const has = async () => (await chat.issueTrackers.list()).folders.some(({ path }) => path === folder);
  for (let tries = 0; (await has()) !== shown && tries < 50; tries++) await sleep(100);
  assert.equal(await has(), shown, folder);
}
const copyOf = (id: string) => copies.find(({ clone }) => clone.id === id);

/** A project with one commit, whose remote is the fake server. The address has a password, as some remotes do. */
function repository(name: string, path = ""): string {
  const folder = join(base, name);
  mkdirSync(join(folder, path), { recursive: true });
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, path, "a.txt"), `${name}\n`);
  writeFileSync(join(folder, ".gitignore"), ".env*\n*.bin\nlink\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "first");
  const bare = join(base, "served", "acme", `${name}.git`);
  git(base, "clone", "-q", "--bare", folder, bare);
  git(bare, "update-server-info");
  git(folder, "remote", "add", "origin", `http://person:made-up-password@127.0.0.1:${port}/acme/${name}.git`);
  return join(folder, path);
}

before(async () => {
  [base, thereBase] = [makeBaseDir(), makeBaseDir()];
  server = createServer(async (request, response) => {
    await gate;
    const file = join(base, "served", decodeURIComponent(new URL(request.url!, "http://x").pathname));
    if (refuse || !existsSync(file)) return void response.writeHead(404).end();
    response.end(readFileSync(file));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  port = (server.address() as AddressInfo).port;
  for (const folder of [base, thereBase]) {
    const { sidecar, chat } = await startComputer(folder);
    sidecars.push(sidecar);
    chats.push(chat);
  }
  way = createTcpServer(async (from) => {
    if (away) return void from.destroy();
    if (slow) await slow;
    const to = connect(Number(new URL(sidecars[1]!.httpBaseUrl).port), "127.0.0.1");
    for (const [socket, other] of [[from, to], [to, from]] as const) {
      sockets.add(socket);
      socket.on("error", () => {}).on("close", () => (sockets.delete(socket), other.destroy()));
      socket.pipe(other);
    }
  });
  await new Promise<void>((resolve) => way.listen(0, "127.0.0.1", resolve));
  const { code } = await chats[1]!.computerLinks.invite({ address: `http://127.0.0.1:${(way.address() as AddressInfo).port}`, access: "full-access" });
  ({ environmentId } = await chats[0]!.computerLinks.connect(code));
  await chats[1]!.projects.changeCloneSettings({ folder: join(thereBase, "work") });
  chats[0]!.projectCopies.watch((all) => { copies = all; history.push(JSON.stringify(all)); }, assert.ifError);
});
after(async () => {
  await Promise.all(chats.map((chat) => chat.close()));
  await Promise.all(sidecars.map((sidecar) => sidecar.stop()));
  goAway();
  way.close();
  server.closeAllConnections();
  server.close();
});

test("the folders of the linked computer are its own, and a session that is not linked gets none", async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const top = join(thereBase, "browse");
  mkdirSync(join(top, "one", "deep"), { recursive: true });
  mkdirSync(join(top, "two"));
  writeFileSync(join(top, "file.txt"), "x");
  const folders = [{ name: "one", path: join(top, "one") }, { name: "two", path: join(top, "two") }];
  assert.deepEqual(await here.projectCopies.browse({ environmentId, path: top }), { path: top, parent: thereBase, folders });
  assert.deepEqual((await here.projectCopies.browse({ environmentId, path: `${top}/` })).folders, folders);
  assert.equal((await here.projectCopies.browse({ environmentId, path: "/" })).parent, null);
  assert.ok((await here.projectCopies.browse({ environmentId, path: "" })).path.startsWith("/"), "the home folder there");
  await assert.rejects(here.projectCopies.browse({ environmentId, path: join(top, "gone") }), { code: "refused" });
  await assert.rejects(here.projectCopies.browse({ environmentId: "not-linked", path: top }), { code: "refused" });
});

test("a project goes to a linked computer with the ignored files that the user picked, byte for byte", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("app");
  const bytes = Buffer.from([0xef, 0xbb, 0xbf, 0, 255, 10]);
  writeFileSync(join(folder, ".env"), SECRET);
  writeFileSync(join(folder, "data.bin"), bytes);
  writeFileSync(join(folder, "other.bin"), "x");
  writeFileSync(join(folder, "large.bin"), Buffer.alloc(1024 * 1024 + 1, 97));

  const { addresses, targets } = await here.projectCopies.prepare({ folder });
  assert.deepEqual(addresses.at(0), { protocol: "https", url: `http://127.0.0.1:${port}/acme/app.git` }, "no password in the address");
  assert.deepEqual(targets.map((target) => [target.environmentId, target.destination]), [[environmentId, join(thereBase, "work", "app")]]);
  const { files } = await here.projectCopies.files({ folder });
  assert.deepEqual(files.map(({ path, usual, tooLarge }) => [path, usual, tooLarge]).sort(), [[".env", true, false], ["data.bin", false, false], ["large.bin", false, true], ["other.bin", false, false]]);
  assert.deepEqual((await here.projectCopies.files({ folder, query: "DATA" })).files.map(({ path }) => path), ["data.bin"]);

  const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination: targets[0]!.destination, files: [".env", "data.bin", "large.bin"] });
  const done = await until(() => copyOf(id)?.files === "failed" && copyOf(id), "end of the copy");
  assert.deepEqual([done.clone.phase, done.failures, done.linked], ["done", [{ path: "large.bin", reason: "too_large" }], true]);
  const there = join(thereBase, "work", "app");
  assert.equal(readFileSync(join(there, "a.txt"), "utf8"), "app\n");
  assert.equal(readFileSync(join(there, ".env"), "utf8"), SECRET);
  assert.deepEqual(readFileSync(join(there, "data.bin")), bytes);
  assert.ok(!existsSync(join(there, "other.bin")));
  assert.ok(!history.join().includes("made-up"), "no content and no password in what the page gets");

  let left = targets.length;
  for (let tries = 0; left && tries < 100; tries++, await sleep(100)) left = (await here.projectCopies.prepare({ folder })).targets.length;
  assert.equal(left, 0, "a computer that has the project is no target");
  await here.projectCopies.dismiss(environmentId, id);
  assert.deepEqual(copies, []);
});

test("a project below the top of its repository opens there in the same folder", { timeout: 120_000 }, async () => {
  const [here, there] = chats as [LocalChat, LocalChat];
  const folder = repository("mono", "apps/web");
  writeFileSync(join(folder, ".env"), SECRET);
  const { targets } = await here.projectCopies.prepare({ folder });
  const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination: targets[0]!.destination, files: [".env"] });
  await until(() => copyOf(id)?.files === "done", "end of the copy");
  const landed = join(thereBase, "work", "mono", "apps/web");
  assert.equal(readFileSync(join(landed, ".env"), "utf8"), SECRET);
  await showsFolder(there, landed, true);
  await here.projectCopies.dismiss(environmentId, id);
});

test("only files of the project go, and only to an address of the project", async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("safe");
  const outside = join(base, "outside.txt");
  writeFileSync(outside, SECRET);
  symlinkSync(outside, join(folder, "link"));
  const input = { folder, environmentId, protocol: "https" as const, destination: join(thereBase, "work", "safe") };
  for (const path of [outside, "../outside.txt", "a/../../outside.txt", ""]) await assert.rejects(here.projectCopies.start({ ...input, files: [path] }), { code: "invalid" }, path);
  await assert.rejects(here.projectCopies.start({ ...input, files: Array.from({ length: 201 }, (_, n) => `${n}`) }), { code: "invalid" });
  await assert.rejects(here.projectCopies.start({ ...input, protocol: "other", files: [] }), { code: "invalid" });
  await assert.rejects(here.projectCopies.start({ ...input, destination: "--x", files: [] }), { code: "invalid" });
  await assert.rejects(here.projectCopies.start({ ...input, environmentId: "unknown", files: [] }), { code: "refused", reason: "not_linked" });
  assert.deepEqual(copies, []);

  const { id } = await here.projectCopies.start({ ...input, files: ["link"] });
  const done = await until(() => copyOf(id)?.files === "failed" && copyOf(id), "end of the copy");
  assert.deepEqual(done.failures, [{ path: "link", reason: "not_read" }]);
  assert.ok(!existsSync(join(input.destination, "link")));
  await here.projectCopies.dismiss(environmentId, id);

  const plain = join(base, "plain");
  mkdirSync(plain);
  assert.deepEqual(await here.projectCopies.prepare({ folder: plain }), { addresses: [], targets: [] });
});

test("a failed clone keeps no file content and reads the files again when it starts again, and a dismissed one leaves the other computer", { timeout: 120_000 }, async () => {
  const [here, there] = chats as [LocalChat, LocalChat];
  const folder = repository("late");
  writeFileSync(join(folder, ".env"), SECRET);
  const destination = join(thereBase, "work", "late");
  refuse = true;
  const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
  assert.ok((await until(() => copyOf(id)?.clone.phase === "failed" && copyOf(id), "failure")).clone.error);
  assert.equal(copyOf(id)!.files, "waiting");
  refuse = false;
  writeFileSync(join(folder, ".env"), "changed later");
  assert.equal(await here.projectCopies.retry(environmentId, id), true);
  await until(() => copyOf(id)?.files === "done", "end of the copy");
  assert.equal(readFileSync(join(destination, ".env"), "utf8"), "changed later", "the content left memory with the failure");
  await here.projectCopies.dismiss(environmentId, id);

  refuse = true;
  const gone = repository("gone");
  const second = await here.projectCopies.start({ folder: gone, environmentId, protocol: "https", destination: join(thereBase, "work", "gone"), files: [] });
  await until(() => copyOf(second.id)?.clone.phase === "failed", "failure");
  await showsFolder(there, join(thereBase, "work", "gone"), true);
  await here.projectCopies.dismiss(environmentId, second.id);
  assert.deepEqual(copies, []);
  await showsFolder(there, join(thereBase, "work", "gone"), false);
  refuse = false;
});

test("files that did not go can go again", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("again");
  const destination = join(thereBase, "work", "again");
  writeFileSync(join(folder, ".env"), SECRET);
  const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env", ".env.late"] });
  await until(() => copyOf(id)?.files === "failed", "failure of one file");
  assert.deepEqual(copyOf(id)!.failures, [{ path: ".env.late", reason: "not_read" }]);
  writeFileSync(join(folder, ".env"), "changed later");
  writeFileSync(join(folder, ".env.late"), SECRET);
  assert.equal(await here.projectCopies.retry(environmentId, id), true);
  await until(() => copyOf(id)?.files === "done", "end of the second try");
  assert.equal(readFileSync(join(destination, ".env.late"), "utf8"), SECRET);
  assert.equal(readFileSync(join(destination, ".env"), "utf8"), SECRET, "only the failed file went again");
  assert.equal(await here.projectCopies.retry(environmentId, id), false);
  await here.projectCopies.dismiss(environmentId, id);
});

test("a second try right after Cancel sends the files one time", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("twice");
  const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination: join(thereBase, "work", "twice"), files: [".env"] });
  await until(() => copyOf(id)?.files === "failed", "failure of the file");
  writeFileSync(join(folder, ".env"), SECRET);
  let answer = () => {};
  slow = new Promise((resolve) => (answer = resolve));
  try {
    goAway();
    away = false;
    await sleep(500);
    history = [];
    assert.equal(await here.projectCopies.retry(environmentId, id), true);
    await sleep(500);
    assert.equal(await here.projectCopies.cancel(environmentId, id), true);
    assert.equal(await here.projectCopies.retry(environmentId, id), true);
    answer();
    await until(() => copyOf(id)?.files === "done", "end of the copy");
    await sleep(1_000);
    assert.equal(copyOf(id)!.files, "done");
    assert.equal(history.filter((all) => all.includes('"files":"copying"')).length, 1, "one loop");
    assert.equal(readFileSync(join(thereBase, "work", "twice", ".env"), "utf8"), SECRET);
    await here.projectCopies.dismiss(environmentId, id);
  } finally {
    answer();
    slow = undefined;
  }
});

test("the files still go when the clone ended while the other computer was away and it forgot the clone", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("forgot");
  const destination = join(thereBase, "work", "forgot");
  writeFileSync(join(folder, ".env"), SECRET);
  const open = holdClones();
  try {
    const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
    goAway();
    open();
    await until(() => existsSync(join(destination, "a.txt")), "clone there");
    await sleep(1_000);
    // What a person does there after a complete clone is no sign of a broken one.
    rmSync(join(destination, "a.txt"));
    await restartThere();
    away = false;
    await until(() => copyOf(id)?.files === "done", "end of the copy");
    assert.equal(copyOf(id)!.clone.phase, "done");
    assert.equal(readFileSync(join(destination, ".env"), "utf8"), SECRET);
    await here.projectCopies.dismiss(environmentId, id);
  } finally {
    open();
    away = false;
  }
});

test("a clone of a repository whose HEAD names no branch is complete without files, and the picked files go", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("headless");
  const bare = join(base, "served", "acme", "headless.git");
  git(bare, "symbolic-ref", "HEAD", "refs/heads/none");
  const destination = join(thereBase, "work", "headless");
  writeFileSync(join(folder, ".env"), SECRET);
  const open = holdClones();
  try {
    const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
    goAway();
    open();
    const refs = join(destination, ".git", "packed-refs");
    await until(() => existsSync(refs) && readFileSync(refs, "utf8").includes("refs/remotes/origin/main"), "clone there");
    await sleep(1_000);
    assert.ok(!existsSync(join(destination, ".git", "index")));
    await restartThere();
    away = false;
    const ended = await until(() => (copyOf(id)?.gone || copyOf(id)?.files === "done") && copyOf(id), "end of the copy");
    assert.deepEqual([ended.clone.phase, ended.files], ["done", "done"]);
    assert.equal(readFileSync(join(destination, ".env"), "utf8"), SECRET);
    await here.projectCopies.dismiss(environmentId, id);
  } finally {
    open();
    away = false;
  }
});

for (const name of ["broke", "erased", "cut"]) test(`a clone that broke off there stays in the list with the files that did not go: ${name}`, { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository(name);
  const destination = join(thereBase, "work", name);
  writeFileSync(join(folder, ".env"), SECRET);
  const open = holdClones();
  try {
    const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
    goAway();
    if (name === "cut") {
      open();
      await until(() => existsSync(join(destination, "a.txt")), "clone there");
      await sleep(1_000);
    }
    await restartThere();
    // Git writes the index after the last file, so a clone that is killed while it writes files has all refs and no index.
    if (name === "cut") for (const path of ["a.txt", ".git/index"]) rmSync(join(destination, path));
    if (name === "erased") rmSync(destination, { recursive: true });
    away = false;
    const gone = await until(() => copyOf(id)?.gone && copyOf(id), "end of the copy");
    assert.deepEqual([gone.clone.phase, gone.files, gone.failures], ["failed", "failed", [{ path: ".env", reason: "not_sent" }]]);
    assert.ok(!existsSync(join(destination, ".env")));
    assert.equal(await here.projectCopies.retry(environmentId, id), false);
    await here.projectCopies.dismiss(environmentId, id);
    assert.deepEqual(copies, []);
  } finally {
    open();
    away = false;
  }
});

test("Cancel and Remove work while the other computer is away, and no file goes when it is back", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const start = async (name: string) => {
    const folder = repository(name);
    writeFileSync(join(folder, ".env"), SECRET);
    return (await here.projectCopies.start({ folder, environmentId, protocol: "https", destination: join(thereBase, "work", name), files: [".env"] })).id;
  };
  const open = holdClones();
  try {
    const [stopped, removed] = [await start("stopped"), await start("removed")];
    goAway();
    assert.equal(await here.projectCopies.cancel(environmentId, stopped), true);
    assert.equal(copyOf(stopped)!.stopping, true);
    await here.projectCopies.dismiss(environmentId, removed);
    assert.equal(copyOf(removed), undefined);
    away = false;
    await until(() => copyOf(stopped)?.clone.phase === "cancelled", "stop of the clone there");
    assert.equal(copyOf(stopped)!.stopping, false);
    open();
    await until(() => existsSync(join(thereBase, "work", "removed", "a.txt")), "clone there");
    await sleep(1_000);
    for (const name of ["stopped", "removed"]) assert.ok(!existsSync(join(thereBase, "work", name, ".env")), name);
    await here.projectCopies.dismiss(environmentId, stopped);
    assert.deepEqual(copies, []);
  } finally {
    open();
    away = false;
  }
});

test("no file goes to a computer whose link ended while Git still cloned", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("ended");
  writeFileSync(join(folder, ".env"), SECRET);
  const destination = join(thereBase, "work", "ended");
  const open = holdClones();
  try {
    const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
    await assert.rejects(here.projectCopies.dismiss(environmentId, id), { code: "invalid" }, "it still runs");
    await here.computerLinks.disconnect(environmentId);
    open();
    await until(() => copyOf(id)?.linked === false, "end of the link");
    assert.deepEqual(copyOf(id)!.failures, [{ path: ".env", reason: "not_sent" }]);
    await sleep(1_000);
    assert.ok(!existsSync(join(destination, ".env")));
    await here.projectCopies.dismiss(environmentId, id);
    assert.deepEqual(copies, []);
  } finally {
    open();
  }
});
