/** A fake `ssh` program leads to a second fake engine on this computer. No test opens a real SSH connection. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import type { FakeSsh } from "../fake/ssh.ts";
import { openLocalChat, startSidecar, type HandoffState, type LocalChat, type Sidecar, type SshComputersState } from "../src/index.ts";
import { createSshComputers } from "../src/ssh-computers.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const SECRET = "made-up secret";
const folder = mkdtempSync(join(tmpdir(), "skynet-ssh-"));
const home = join(folder, "home");
const old = { PATH: process.env["PATH"], HOME: process.env["HOME"] };
const sidecars: Sidecar[] = [];

before(async () => {
  mkdirSync(join(home, ".ssh"), { recursive: true });
  writeFileSync(join(home, ".ssh/config"), "Host studio\n  HostName 192.0.2.7\n  Port 2222\n  IdentityFile ~/.ssh/private-name\nHost *\n  User nobody\n");
  writeFileSync(join(folder, "ssh"), `#!/bin/sh\nexec "${process.execPath}" "${join(adapterDir, "fake/ssh.ts")}" "${folder}" "$@"\n`);
  chmodSync(join(folder, "ssh"), 0o755);
  process.env["PATH"] = `${folder}:${old.PATH}`;
  process.env["HOME"] = home;
  for (let count = 0; count < 2; count++) sidecars.push(await startSidecar(sidecarOptions(makeBaseDir())));
});
after(async () => {
  Object.assign(process.env, old);
  await Promise.all(sidecars.map((sidecar) => sidecar.stop()));
  rmSync(folder, { recursive: true, force: true });
});
beforeEach(() => writeFileSync(join(folder, "ssh.log"), ""));

const act = (mode: FakeSsh["mode"]) =>
  writeFileSync(join(folder, "ssh.json"), JSON.stringify({ mode, password: SECRET, remotePort: Number(new URL(sidecars[1]!.httpBaseUrl).port), credential: sidecars[1]!.bootstrapToken } satisfies FakeSsh));
const calls = () =>
  readFileSync(join(folder, "ssh.log"), "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line) as { pid: number; forward: boolean; args: string[] });
const lives = (pid: number) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

async function open(stateFile?: string) {
  const chat: LocalChat = await openLocalChat({ httpBaseUrl: sidecars[0]!.httpBaseUrl, credential: sidecars[0]!.bootstrapToken, ...(stateFile ? { stateFile } : {}) });
  const states: SshComputersState[] = [];
  chat.sshComputers.watch((state) => states.push(state), assert.ifError);
  const until = async (match: (state: SshComputersState) => unknown, what: string) => {
    for (let tries = 600; tries > 0; tries--) {
      const state = states.at(-1);
      if (state && match(state)) return state;
      await sleep(100);
    }
    assert.fail(`No ${what}. Last state: ${JSON.stringify(states.at(-1))}`);
  };
  return { chat, states, until };
}

test("the hosts come from the SSH config, with names and addresses only", async () => {
  act("ok");
  const { chat } = await open();
  try {
    const hosts = await chat.sshComputers.hosts();
    assert.deepEqual(hosts.map(({ alias }) => alias), ["studio"]);
    assert.ok(!JSON.stringify(hosts).includes("private-name"), "no key file");
    assert.deepEqual(calls(), [], "a list opens no connection");
  } finally {
    await chat.close();
  }
});

test("a wrong address or a missing yes never starts ssh", async () => {
  act("ok");
  const { chat } = await open();
  try {
    for (const host of ["-oProxyCommand=touch /tmp/x", "", "a b", "user@-x", "-l@studio"]) {
      await assert.rejects(chat.sshComputers.add({ host, agreed: true }), { code: "invalid" }, host);
    }
    for (const port of [0, 65_536, 1.5]) await assert.rejects(chat.sshComputers.add({ host: "studio", port, agreed: true }), { code: "invalid" });
    await assert.rejects(chat.sshComputers.add({ host: "studio" } as never), { code: "invalid" });
    assert.deepEqual(calls(), []);
  } finally {
    await chat.close();
  }
});

test("a policy without linked computers stops the add before ssh starts", async () => {
  act("ok");
  const connection = { call: async () => ({ environment: { serverVersion: "1.0.0" }, managedPolicy: { limits: { linkedEnvironments: false } } }) };
  const ssh = createSshComputers({ connection: connection as never });
  try {
    const problem = new Promise((resolve) => ssh.api.watch(({ adding }) => adding?.problem && resolve(adding.problem), assert.ifError));
    await ssh.api.add({ host: "studio", agreed: true });
    assert.deepEqual(await problem, { reason: "disabled", detail: null, command: null });
    assert.deepEqual(calls(), []);
  } finally {
    await ssh.close();
  }
});

test("a computer is added, comes back after a lost tunnel and a restart, and is removed", { timeout: 240_000 }, async () => {
  act("ok");
  const stateFile = join(makeBaseDir(), "state.json");
  const saved = join(stateFile, "../skynet-ssh-computers.json");
  const first = await open(stateFile);
  let environmentId = "";
  try {
    await first.chat.sshComputers.add({ host: "tester@studio", port: 2222, agreed: true });
    const { computers } = await first.until(({ computers, adding }) => computers.length > 0 && !adding, "added computer");
    environmentId = computers[0]!.environmentId;
    assert.deepEqual([computers[0]!.host, computers[0]!.username, computers[0]!.status, computers[0]!.problem], ["studio", "tester", "connected", null]);
    const [link] = await first.chat.computerLinks.list();
    assert.deepEqual([link!.environmentId, link!.access, link!.status], [environmentId, "full-access", "online"]);
    for (const { args } of calls()) assert.ok(args.includes("studio") || args.includes("tester@studio"), "the host is one argument");
    assert.equal(statSync(saved).mode & 0o777, 0o600);

    const tunnel = calls().findLast(({ forward }) => forward)!;
    process.kill(tunnel.pid);
    await first.chat.sshComputers.reconnect(environmentId);
    await first.until(({ computers }) => computers[0]?.status === "connected", "computer after the lost tunnel");
    assert.notEqual(calls().findLast(({ forward }) => forward)!.pid, tunnel.pid);
    assert.equal((await first.chat.computerLinks.list())[0]!.status, "online");
  } finally {
    await first.chat.close();
  }
  assert.ok(!calls().some(({ forward, pid }) => forward && lives(pid)), "the end of the engine closes the tunnel");

  const second = await open(stateFile);
  try {
    await second.until(({ computers }) => computers[0]?.status === "connected", "computer after the restart");
    assert.equal((await second.chat.computerLinks.list())[0]!.status, "online");
    assert.deepEqual(await second.chat.sshComputers.remove(environmentId), { stoppedThere: true });
    assert.deepEqual(second.states.at(-1)!.computers, []);
    assert.deepEqual(await second.chat.computerLinks.list(), []);
    assert.equal(readFileSync(saved, "utf8"), "[]");
    await assert.rejects(second.chat.sshComputers.remove(environmentId), { code: "not_found" });
  } finally {
    await second.chat.close();
  }
});

test("a chat moves to an SSH computer, also after the tunnel of that computer came back", { timeout: 240_000 }, async () => {
  act("ok");
  const model = { account: FAKE_ACCOUNT, model: "default" };
  const folders = ["here", "there"].map((name) => {
    const repository = join(makeBaseDir(), name);
    mkdirSync(repository);
    writeFileSync(join(repository, "a.txt"), "one\n");
    const date = "2026-01-01T00:00:00Z";
    for (const args of [["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "first"], ["remote", "add", "origin", "https://example.invalid/acme/over-ssh.git"]])
      execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd: repository, env: { ...process.env, GIT_AUTHOR_DATE: date, GIT_COMMITTER_DATE: date } });
    return repository;
  });
  const there = () => openLocalChat({ httpBaseUrl: sidecars[1]!.httpBaseUrl, credential: sidecars[1]!.bootstrapToken });
  const other = await there();
  await other.threads.create({ id: "there", folder: folders[1]!, title: "there", model, permissionMode: "auto-accept-edits" });
  await other.close();

  const { chat, until } = await open(join(makeBaseDir(), "state.json"));
  const move = async (id: string) => {
    await chat.threads.create({ id, folder: folders[0]!, title: id, model, permissionMode: "auto-accept-edits" });
    const view = watch(chat, id);
    await chat.turns.send(id, { messageId: crypto.randomUUID(), text: "[[say:hello]]" });
    await view.frame("turn_end");
    view.stop();
    const [computer] = (await chat.handoff.options(id)).computers;
    assert.equal(computer?.block, null, JSON.stringify(computer));
    const end = new Promise<HandoffState>((resolve, reject) => {
      const stop = chat.handoff.watch(id, (state) => state && ["moved", "failed"].includes(state.phase) && (queueMicrotask(() => stop()), resolve(state)), reject);
    });
    await chat.handoff.start(id, computer!.environmentId, computer!.projectId ?? undefined);
    assert.equal((await end).phase, "moved", JSON.stringify(await end));
  };
  try {
    await chat.sshComputers.add({ host: "tester@studio", agreed: true });
    const { computers } = await until(({ computers, adding }) => computers.length > 0 && !adding, "added computer");
    await move("over-ssh");
    process.kill(calls().findLast(({ forward }) => forward)!.pid);
    await chat.sshComputers.reconnect(computers[0]!.environmentId);
    await until(({ computers }) => computers[0]?.status === "connected", "computer after the lost tunnel");
    await move("over-ssh-again");
    await chat.sshComputers.remove(computers[0]!.environmentId);
  } finally {
    await chat.close();
  }
  const after = await there();
  try {
    const titles = (await after.threads.list()).map(({ title }) => title);
    assert.ok(titles.includes("over-ssh") && titles.includes("over-ssh-again"), titles.join());
  } finally {
    await after.close();
  }
});

test("a password is asked, is used and is never kept in a file or a state", { timeout: 240_000 }, async () => {
  act("password");
  const stateFile = join(makeBaseDir(), "state.json");
  const { chat, states, until } = await open(stateFile);
  try {
    await chat.sshComputers.add({ host: "studio", agreed: true });
    const { prompt } = await until((state) => state.prompt, "password question");
    assert.equal(prompt!.attempt, 1);
    await assert.rejects(chat.sshComputers.answer(prompt!.id, "a\nb"), { code: "invalid" });
    await chat.sshComputers.answer(prompt!.id, "wrong");
    const again = await until((state) => state.prompt && state.prompt.id !== prompt!.id, "second question");
    assert.equal(again.prompt!.attempt, 2);
    await chat.sshComputers.answer(again.prompt!.id, SECRET);
    const { computers } = await until((state) => state.computers.length > 0, "added computer");
    await assert.rejects(chat.sshComputers.answer(again.prompt!.id, SECRET), { code: "not_found" });
    assert.ok(!JSON.stringify(states).includes(SECRET));
    assert.ok(!readFileSync(join(stateFile, "../skynet-ssh-computers.json"), "utf8").includes(SECRET));
    assert.ok(!readFileSync(join(folder, "ssh.log"), "utf8").includes(SECRET), "not in the arguments");
    await chat.close();

    const next = await open(stateFile);
    try {
      const state = await next.until(({ computers }) => computers[0]?.status === "needs_password", "computer that needs the password");
      assert.equal(state.prompt, null, "the start of the app asks nothing");
      await next.chat.sshComputers.reconnect(computers[0]!.environmentId);
      const asked = await next.until((state) => state.prompt, "question after the click");
      await next.chat.sshComputers.dismissPrompt(asked.prompt!.id);
      await next.until(({ computers, prompt }) => !prompt && computers[0]?.status === "needs_password", "computer without an answer");
      await next.chat.sshComputers.remove(computers[0]!.environmentId);
    } finally {
      await next.chat.close();
    }
  } finally {
    await chat.close();
  }
});

test("each failure has its own reason, and a cancelled add leaves nothing", { timeout: 240_000 }, async () => {
  const { chat, until } = await open();
  try {
    for (const [mode, reason] of [["host_key", "host_key"], ["host_key_changed", "host_key_changed"], ["down", "unreachable"], ["no_install", "start_failed"]] as const) {
      act(mode);
      await chat.sshComputers.add({ host: "studio", port: 2222, agreed: true });
      const { adding, computers } = await until((state) => state.adding?.problem, mode);
      assert.equal(adding!.problem!.reason, reason);
      assert.equal(adding!.problem!.command, reason.startsWith("host_key") ? "ssh -p 2222 studio" : null);
      assert.ok(!adding!.problem!.detail?.includes("T3 Code"));
      assert.deepEqual(computers, []);
    }
    act("password");
    await chat.sshComputers.add({ host: "studio", agreed: true });
    await until((state) => state.prompt, "password question");
    await assert.rejects(chat.sshComputers.add({ host: "other", agreed: true }), { code: "refused" });
    await chat.sshComputers.cancelAdd();
    await until((state) => !state.adding && !state.prompt, "end of the add");
    assert.deepEqual(await chat.computerLinks.list(), []);
    assert.ok(!calls().some(({ forward, pid }) => forward && lives(pid)));
  } finally {
    await chat.close();
  }
});
