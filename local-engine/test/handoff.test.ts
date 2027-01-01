/** A move of a chat between two fake engines on this computer. No other computer takes part. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { T3Connection } from "../src/connection.ts";
import { openLocalChat, startSidecar, type HandoffState, type LocalChat, type Sidecar } from "../src/index.ts";
import { ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { FAKE_ACCOUNT, letMove, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

interface Engine {
  readonly base: string;
  readonly sidecar: Sidecar;
  readonly chat: LocalChat;
  readonly raw: T3Connection;
}
let first: Engine;
let second: Engine;
let environmentId: string;
const started: Sidecar[] = [];

const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });
const model = { account: FAKE_ACCOUNT, model: "default" };

async function engine(): Promise<Engine> {
  const base = makeBaseDir();
  const sidecar = await startSidecar(sidecarOptions(base));
  started.push(sidecar);
  const { httpBaseUrl, bootstrapToken: credential } = sidecar;
  // A second sign-in with the same token ends the first one, so the raw connection gets its own.
  const starter = await T3Connection.connect({ httpBaseUrl, credential });
  const raw = await T3Connection.connect({ httpBaseUrl, credential: await pairingToken(starter, {}) });
  await starter.close();
  return { base, sidecar, chat: await openLocalChat({ httpBaseUrl, credential }), raw };
}

async function pairingToken({ http }: T3Connection, body: object): Promise<string> {
  const answer = await fetch(`${http.baseUrl}/api/auth/pairing-token`, {
    method: "POST",
    headers: { authorization: http.authorization, "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  assert.equal(answer.status, 200, await answer.clone().text());
  return ((await answer.json()) as { credential: string }).credential;
}

/** The same repository on both computers. T3 matches them by the address of the remote. */
async function project(name: string): Promise<{ readonly here: string; readonly there: string }> {
  const [here, there] = [first, second].map(({ base }) => {
    const folder = join(base, name);
    mkdirSync(folder);
    git(folder, "init", "-q", "-b", "main");
    writeFileSync(join(folder, ".gitignore"), "secret.txt\n");
    writeFileSync(join(folder, "a.txt"), "one\n");
    git(folder, "add", ".");
    execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "first"], {
      cwd: folder, env: { ...process.env, GIT_AUTHOR_DATE: "2026-01-01T00:00:00Z", GIT_COMMITTER_DATE: "2026-01-01T00:00:00Z" },
    });
    git(folder, "remote", "add", "origin", `https://example.invalid/acme/${name}.git`);
    return folder;
  }) as [string, string];
  return { here, there };
}

async function open(id: string, folder: string) {
  await first.chat.threads.create({ id, folder, title: id, model, permissionMode: "auto-accept-edits" });
  const view = watch(first.chat, id);
  const states: Array<HandoffState | null> = [];
  const stop = first.chat.handoff.watch(id, (state) => states.push(state), assert.ifError);
  const phase = async (wanted: HandoffState["phase"] | null) => {
    for (let tries = 0; tries < 600; tries++) {
      const last = states.at(-1);
      if (states.length > 0 && (last?.phase ?? null) === wanted) return last;
      await sleep(100);
    }
    throw new Error(`No ${wanted}. Got ${JSON.stringify(states)}`);
  };
  return { ...view, phase, states, stop: () => (stop(), view.stop()), say: (text: string) => first.chat.turns.send(id, { messageId: crypto.randomUUID(), text }) };
}

before(async () => {
  [first, second] = await Promise.all([engine(), engine()]);
  assert.equal(await first.chat.handoff.linked(), false);
  await first.raw.call(WS_METHODS.peerLinksLink, { url: second.sidecar.httpBaseUrl, pairingCode: await pairingToken(second.raw, { access: "full-access", purpose: "peer-link" }), access: "full-access" });
  environmentId = (await first.raw.call(WS_METHODS.peerLinksList, {})).links[0]!.environmentId;
});
after(async () => {
  for (const one of [first, second]) {
    await one?.raw.close();
    await one?.chat.close();
  }
  // A setup that fails halfway must not leave a server that keeps this process alive.
  for (const sidecar of started) await sidecar.stop();
});

test("the chat and its open work arrive, and ignored files stay here", async () => {
  const { here, there } = await project("moves");
  await second.chat.threads.create({ id: "there", folder: there, title: "there", model, permissionMode: "auto-accept-edits" });
  const chat = await open("moves", here);
  await chat.say("[[say:hello from here]]");
  await chat.frame("turn_end");
  writeFileSync(join(here, "a.txt"), "two\n");
  writeFileSync(join(here, "secret.txt"), "key\n");

  const options = await first.chat.handoff.options("moves");
  assert.equal(await first.chat.handoff.linked(), true);
  assert.equal(options.computers.length, 1);
  assert.equal(options.computers[0]!.block, null, JSON.stringify(options));
  assert.equal(options.messages, 2);
  assert.equal(options.code?.branch, "main");
  assert.equal(options.code?.filesNotCommitted, 1);
  assert.equal(options.waits, false);

  await first.chat.handoff.start("moves", environmentId, options.computers[0]!.projectId ?? undefined);
  await letMove(first.chat, "moves");
  assert.equal((await chat.phase("moved"))?.phase, "moved", JSON.stringify(chat.states));
  assert.ok(chat.states.some((state) => state?.phase === "moving"));
  chat.stop();

  const arrived = (await second.chat.threads.list()).find(({ title }) => title === "moves");
  assert.ok(arrived);
  const folder = await arrivedFolder(arrived.id);
  assert.equal(readFileSync(join(folder, "a.txt"), "utf8"), "two\n");
  assert.equal(existsSync(join(folder, "secret.txt")), false);
  assert.equal(readFileSync(join(here, "secret.txt"), "utf8"), "key\n");
  const view = watch(second.chat, arrived.id);
  await view.until(() => (view.reply().includes("hello from here") ? true : undefined), "the old answer");
  view.stop();
});

/** The folder that the move made on the second computer. */
function arrivedFolder(chatId: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const stop = second.raw.subscribe(
      ORCHESTRATION.subscribeShell,
      () => ({}),
      (event) => {
        const thread = event.kind === "snapshot" ? event.snapshot.threads.find(({ id }) => id === chatId) : undefined;
        if (thread?.worktreePath) resolve(thread.worktreePath), queueMicrotask(() => stop());
      },
      reject,
    );
  });
}

test("a computer without the repository takes nothing", async () => {
  const { here } = await project("only-here");
  const chat = await open("only-here", here);
  const { computers } = await first.chat.handoff.options("only-here");
  assert.deepEqual(computers.map(({ block }) => block), ["no_repository"]);
  chat.stop();
});

test("a move waits for the answer, and the user can keep the chat here", async () => {
  const { here, there } = await project("waits");
  await second.chat.threads.create({ id: "waits-there", folder: there, title: "waits-there", model, permissionMode: "auto-accept-edits" });
  const chat = await open("waits", here);
  await chat.say("[[sleep:4000]][[say:late]]");
  for (let tries = 0; tries < 50 && !(await first.chat.handoff.options("waits")).waits; tries++) await sleep(50);
  await first.chat.handoff.start("waits", environmentId);
  await chat.phase("waiting");
  await assert.rejects(first.chat.handoff.start("waits", environmentId), { code: "refused" });
  await first.chat.handoff.cancel("waits");
  await chat.phase(null);
  await chat.frame("turn_end");
  await sleep(500);
  assert.equal(chat.states.at(-1), null);

  await chat.say("[[sleep:2000]][[say:again]]");
  for (let tries = 0; tries < 50 && !(await first.chat.handoff.options("waits")).waits; tries++) await sleep(50);
  await first.chat.handoff.start("waits", environmentId);
  await chat.phase("waiting");
  await letMove(first.chat, "waits");
  await chat.phase("moved");
  chat.stop();
});

test("a move that fails loses nothing: the chat goes on here", async () => {
  const { here, there } = await project("fails");
  await second.chat.threads.create({ id: "fails-there", folder: there, title: "fails-there", model, permissionMode: "auto-accept-edits" });
  const chat = await open("fails", here);
  await chat.say("[[say:before]]");
  await chat.frame("turn_end");
  writeFileSync(join(here, "a.txt"), "not committed\n");
  await second.sidecar.stop();

  await first.chat.handoff.start("fails", environmentId);
  await letMove(first.chat, "fails");
  const failed = await chat.phase("failed");
  assert.equal(failed?.phase === "failed" && failed.reason, "offline");
  assert.equal(readFileSync(join(here, "a.txt"), "utf8"), "not committed\n");
  assert.match(chat.reply(), /before/);
  await first.chat.handoff.retry("fails");
  const again = letMove(first.chat, "fails");
  await chat.phase("moving");
  await again;
  await chat.phase("failed");
  await first.chat.handoff.cancel("fails");
  await chat.phase(null);
  await chat.say("[[say:after]]");
  await chat.frame("turn_end", 1);
  assert.match(chat.reply(), /after/);
  chat.stop();
});
