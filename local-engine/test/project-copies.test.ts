/** Two fake engines on this computer. One copies a project to the other: Git clones from a fake server on 127.0.0.1, and ignored files go over the link. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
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

async function until<T>(read: () => T | undefined | false, what: string): Promise<T> {
  for (let tries = 0; tries < 300; tries++) {
    const value = read();
    if (value) return value;
    await sleep(100);
  }
  assert.fail(`No ${what}: ${JSON.stringify(copies)}`);
}

const git = (cwd: string, ...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });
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
    const options = sidecarOptions(folder);
    // The sandbox blocks the git of Xcode in /Applications. This one runs.
    const sidecar = await startSidecar({ ...options, env: { ...options.env, DEVELOPER_DIR: "/Library/Developer/CommandLineTools" } });
    sidecars.push(sidecar);
    chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
  }
  const { code } = await chats[1]!.computerLinks.invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" });
  ({ environmentId } = await chats[0]!.computerLinks.connect(code));
  await chats[1]!.projects.changeCloneSettings({ folder: join(thereBase, "work") });
  chats[0]!.projectCopies.watch((all) => { copies = all; history.push(JSON.stringify(all)); }, assert.ifError);
});
after(async () => {
  await Promise.all(chats.map((chat) => chat.close()));
  await Promise.all(sidecars.map((sidecar) => sidecar.stop()));
  server.closeAllConnections();
  server.close();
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

test("a failed clone keeps the files until it starts again, and a dismissed one leaves the other computer", { timeout: 120_000 }, async () => {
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
  assert.equal(readFileSync(join(destination, ".env"), "utf8"), SECRET, "the file as it was at the start");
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

test("no file goes to a computer whose link ended while Git still cloned", { timeout: 120_000 }, async () => {
  const [here] = chats as [LocalChat, LocalChat];
  const folder = repository("ended");
  writeFileSync(join(folder, ".env"), SECRET);
  const destination = join(thereBase, "work", "ended");
  let open = () => {};
  gate = new Promise((resolve) => (open = resolve));
  try {
    const { id } = await here.projectCopies.start({ folder, environmentId, protocol: "https", destination, files: [".env"] });
    await assert.rejects(here.projectCopies.dismiss(environmentId, id), { code: "invalid" }, "it still runs");
    await here.computerLinks.disconnect(environmentId);
    open();
    await until(() => copyOf(id)?.linked === false, "end of the link");
    await sleep(1_000);
    assert.ok(!existsSync(join(destination, ".env")));
    await here.projectCopies.dismiss(environmentId, id);
    assert.deepEqual(copies, []);
  } finally {
    open();
  }
});
