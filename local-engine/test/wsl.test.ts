/** A fake `wsl.exe` leads to a second fake engine on this computer. No test needs Windows or a real Linux system. */
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { T3Connection } from "../src/connection.ts";
import type { FakeWsl } from "../fake/wsl.ts";
import { startSidecar, type Sidecar, type SshComputersState } from "../src/index.ts";
import { createSshComputers } from "../src/ssh-computers.ts";
import { WS_METHODS } from "../src/t3.ts";
import { findWsl } from "../src/wsl.ts";
import { adapterDir, makeBaseDir, sidecarOptions } from "./harness.ts";

const folder = mkdtempSync(join(tmpdir(), "skynet-wsl-"));
const state = join(folder, "linux/.t3/ssh-launch/skynet-wsl");
const sidecars: Sidecar[] = [];

before(async () => {
  mkdirSync(join(folder, "System32"));
  mkdirSync(join(folder, "linux"));
  for (const program of ["wsl", "reg"]) {
    writeFileSync(join(folder, `System32/${program}.exe`), `#!/bin/sh\nexec "${process.execPath}" "${join(adapterDir, "fake/wsl.ts")}" "${folder}" ${program} "$@"\n`, { mode: 0o755 });
  }
  for (let count = 0; count < 2; count++) sidecars.push(await startSidecar(sidecarOptions(makeBaseDir())));
});
after(async () => {
  await Promise.all(sidecars.map((sidecar) => sidecar.stop()));
  rmSync(folder, { recursive: true, force: true });
});
beforeEach(() => writeFileSync(join(folder, "wsl.log"), ""));

const act = (mode: FakeWsl["mode"]) =>
  writeFileSync(join(folder, "wsl.json"), JSON.stringify({ mode, remotePort: Number(new URL(sidecars[1]!.httpBaseUrl).port), credential: sidecars[1]!.bootstrapToken } satisfies FakeWsl));
const calls = () =>
  readFileSync(join(folder, "wsl.log"), "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line) as { pid: number; program: string; args: string[] });
const holds = () => calls().filter(({ args }) => args.at(-1) === "cat");
const lives = (pid: number) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};
const gone = async (pid: number) => {
  for (let tries = 100; tries > 0 && lives(pid); tries--) await sleep(50);
  return !lives(pid);
};
const look = () => findWsl("win32", folder);

function open(connection: Pick<T3Connection, "call">, stateFolder?: string) {
  const ssh = createSshComputers({ connection: connection as T3Connection }, stateFolder, look);
  const states: SshComputersState[] = [];
  ssh.api.watch((next) => states.push(next), assert.ifError);
  const until = async (match: (next: SshComputersState) => unknown, what: string) => {
    for (let tries = 600; tries > 0; tries--) {
      if (states.length && match(states.at(-1)!)) return states.at(-1)!;
      await sleep(100);
    }
    assert.fail(`No ${what}. Last state: ${JSON.stringify(states.at(-1))}`);
  };
  return { ...ssh, states, until };
}
const connect = () => T3Connection.connect({ httpBaseUrl: sidecars[0]!.httpBaseUrl, credential: sidecars[0]!.bootstrapToken });

test("WSL is there only on Windows with the WSL service", async () => {
  act("ok");
  assert.equal(await findWsl("darwin", folder), null);
  assert.equal(await findWsl("win32", join(folder, "linux")), null, "no program");
  assert.ok(await look());
  act("stub");
  assert.equal(await look(), null, "the program that only offers the install");
  act("unreadable");
  assert.ok(await look(), "a registry that nobody can read says nothing about WSL");
});

test("the list names the Linux systems and the default", async () => {
  act("ok");
  const { api, close } = open({ call: assert.fail as never });
  try {
    assert.deepEqual(await api.distros(), [{ name: "Ubuntu-24.04", isDefault: true }, { name: "Debian", isDefault: false }]);
    assert.ok(calls().every(({ args }) => !args.includes("--exec")), "a list starts nothing in Linux");
  } finally {
    await close();
  }
});

test("a wrong name, a missing yes or a managed computer never starts WSL", async () => {
  act("ok");
  const { api, close, until } = open({ call: (async () => ({ environment: { serverVersion: "1.0.0" }, managedPolicy: {} })) as never });
  try {
    for (const distro of ["--shutdown", "", "a/b", "a;b", "..", 1]) await assert.rejects(api.addWsl({ distro, agreed: true } as never), { code: "invalid" }, String(distro));
    await assert.rejects(api.addWsl({ distro: "Debian" } as never), { code: "invalid" });
    await api.addWsl({ distro: "Debian", agreed: true });
    const { adding } = await until(({ adding: now }) => now?.problem, "problem");
    assert.deepEqual([adding!.host, adding!.wsl, adding!.problem!.reason], ["Debian", true, "disabled"]);
    assert.deepEqual(calls(), []);
  } finally {
    await close();
  }
});

test("a Linux system without curl says so, and may sleep again", { timeout: 120_000 }, async () => {
  act("no_install");
  const connection = await connect();
  const { api, close, until } = open(connection);
  try {
    await api.addWsl({ distro: "Debian", agreed: true });
    const { adding } = await until(({ adding: now }) => now?.problem, "problem");
    assert.equal(adding!.problem!.reason, "start_failed");
    assert.match(adding!.problem!.detail!, /needs curl or wget/);
    assert.ok(await gone(holds()[0]!.pid));
  } finally {
    await close();
    await connection.close();
  }
});

test("a Linux system is added, comes back after a restart, and is removed with its engine", { timeout: 240_000 }, async () => {
  act("ok");
  const stateFolder = makeBaseDir();
  const connection = await connect();
  const first = open(connection, stateFolder);
  let environmentId = "";
  try {
    await first.api.addWsl({ distro: "Ubuntu-24.04", agreed: true });
    const { computers } = await first.until(({ computers: now, adding }) => now.length > 0 && !adding, "added Linux system");
    environmentId = computers[0]!.environmentId;
    assert.deepEqual([computers[0]!.host, computers[0]!.wsl, computers[0]!.status], ["Ubuntu-24.04", true, "connected"]);
    assert.match(readFileSync(join(state, "port"), "utf8"), /^\d+\n$/, "Windows picked the port");
    assert.equal(holds().length, 1);
    assert.ok(lives(holds()[0]!.pid), "the Linux system stays awake");
  } finally {
    await first.close();
  }
  assert.ok(await gone(holds()[0]!.pid), "the end of the engine lets it sleep");
  assert.ok(!readFileSync(join(stateFolder, "skynet-ssh-computers.json"), "utf8").includes(sidecars[1]!.bootstrapToken));

  const second = open(connection, stateFolder);
  try {
    await second.until(({ computers }) => computers[0]?.status === "connected", "Linux system after the restart");
    const server = Number(readFileSync(join(state, "pid"), "utf8"));
    assert.ok(lives(server));
    assert.deepEqual(await second.api.remove(environmentId), { stoppedThere: true });
    assert.ok(await gone(server), "its engine ends");
    assert.deepEqual(second.states.at(-1)!.computers, []);
    assert.ok(await gone(holds().at(-1)!.pid));
  } finally {
    await second.close();
    await connection.close();
  }
});

test("a late cancel of an add lets the Linux system sleep", { timeout: 120_000 }, async () => {
  act("ok");
  const connection = await connect();
  const reached = Promise.withResolvers<void>();
  const go = Promise.withResolvers<void>();
  const call = async (method: never, input: never) => {
    if (method === WS_METHODS.peerLinksLink) {
      reached.resolve();
      await go.promise;
    }
    return connection.call(method, input);
  };
  const { api, close } = open({ call } as never);
  try {
    await api.addWsl({ distro: "Debian", agreed: true });
    await reached.promise;
    await api.cancelAdd();
    go.resolve();
    assert.ok(await gone(holds()[0]!.pid));
    assert.deepEqual((await connection.call(WS_METHODS.peerLinksList, {})).links, []);
  } finally {
    go.resolve();
    await close();
    await connection.close();
  }
});

test("an end during the first question to the engine wakes no Linux system", async () => {
  act("ok");
  const go = Promise.withResolvers<unknown>();
  const { api, close } = open({ call: () => go.promise } as never);
  await api.addWsl({ distro: "Debian", agreed: true });
  await close();
  go.resolve({ environment: { serverVersion: "1.0.0" } });
  await sleep(1_500);
  assert.deepEqual(holds(), []);
});
