/** A second client pairs by a link, as T3's phone app does, against a real T3 server with the fake CLI. */
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import { Exposure } from "../src/exposure.ts";
import { openLocalChat, type PhoneAccessState } from "../src/index.ts";
import { createPhoneAccess } from "../src/phone-access.ts";
import { Shell } from "../src/shell.ts";
import { AuthStandardClientScopes, ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { createTurns } from "../src/turns.ts";
import { LocalChatError } from "../src/types.ts";
import { webPortOf } from "../src/web-port.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions, startTestSidecar, watch } from "./harness.ts";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

async function until<T>(find: () => T | undefined | false | Promise<T | undefined | false>, what: string, ms = 30_000): Promise<T> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const value = await find();
    if (value) return value;
    await sleep(100);
  }
  assert.fail(what);
}

test("a phone pairs by a one-time link, sees and continues a chat, is listed, and loses access", { timeout: 120_000 }, async () => {
  const { sidecar, baseDir } = await startTestSidecar();
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  let phone: T3Connection | undefined;
  try {
    const states: PhoneAccessState[] = [];
    chat.phoneAccess.watch((state) => states.push(state), (error) => assert.fail(error));
    const now = () => states.at(-1);
    await until(() => now(), "first state");
    assert.deepEqual(now(), { network: false, tailscale: false, tailscalePort: 443, canChange: false, blocked: false, addresses: [], browser: "none", links: [], devices: [], computers: [], apps: [] });
    await assert.rejects(chat.phoneAccess.setNetworkAccess(true), { code: "unsupported" });

    const folder = join(baseDir, "project");
    mkdirSync(folder);
    const secret = "mcp-secret-".padEnd(43, "x");
    await chat.threads.create({ id: "one", folder, title: "From the Mac", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required", toolServer: { url: "http://127.0.0.1:9/mcp", token: secret } });

    // A link that the person takes back does not work.
    const cancelled = await chat.phoneAccess.createLink({ address: sidecar.httpBaseUrl, scopes: ["orchestration:read"] });
    await until(() => now()?.links.some(({ id }) => id === cancelled.id), "open link");
    await chat.phoneAccess.cancelLink(cancelled.id);
    await until(() => now()?.links.length === 0, "cancelled link");
    for (const scopes of [undefined, [], ["orchestration:read", "orchestration:read"], ["review:write"]])
      await assert.rejects(chat.phoneAccess.createLink({ address: sidecar.httpBaseUrl, scopes: scopes! }), { code: "invalid" }, String(scopes));
    const chosen = await chat.phoneAccess.createLink({ address: sidecar.httpBaseUrl, scopes: ["terminal:read", "orchestration:read"] });
    const narrow = await until(() => now()?.links.find(({ id }) => id === chosen.id), "the link of two permissions");
    assert.deepEqual([...narrow.scopes!].sort(), ["orchestration:read", "terminal:read"]);
    const codeOf = (url: string) => new URLSearchParams(new URL(url).hash.slice(1)).get("token")!;
    await assert.rejects(T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: codeOf(cancelled.url) }));

    const exchanged = await fetch(new URL("/api/auth/browser-session", sidecar.httpBaseUrl), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ credential: codeOf(chosen.url) }) });
    const { permissions } = (await exchanged.json()) as { permissions: string[] };
    assert.deepEqual([...permissions].sort(), ["orchestration:read", "terminal:read"]);
    await chat.phoneAccess.revokeAllDevices();

    const link = await chat.phoneAccess.createLink({ address: sidecar.httpBaseUrl, label: "  My phone ", scopes: AuthStandardClientScopes });
    assert.equal(new URL(link.url).pathname, "/pair");
    assert.equal(new URL(link.appUrl).searchParams.get("pairingUrl"), link.url);
    const listed = await until(() => now()?.links.find(({ id }) => id === link.id), "new link");
    assert.equal(listed.label, "My phone");
    assert.deepEqual([...listed.scopes!].sort(), [...AuthStandardClientScopes].sort());
    assert.ok(!JSON.stringify(states).includes(codeOf(link.url)), "the list holds no code");

    phone = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: codeOf(link.url) });
    const device = await until(() => now()?.devices.find(({ connected }) => connected), "paired device");
    assert.equal(now()!.devices.length, 1);
    assert.equal(now()!.links.length, 0);
    await assert.rejects(T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: codeOf(link.url) }), "one use only");

    let shell = "";
    phone.subscribe(ORCHESTRATION.subscribeShell, () => ({}), (item) => void (shell += JSON.stringify(item)), () => {});
    await until(() => shell.includes("From the Mac"), "the chat on the phone");
    let config = "";
    phone.subscribe(WS_METHODS.subscribeServerConfig, () => ({}), (item) => void (config += JSON.stringify(item)), () => {});
    await until(() => config.includes('"snapshot"'), "the settings on the phone");
    assert.match(readFileSync(join(baseDir, "userdata", "settings.json"), "utf8"), /skynet-/, "the chat has its tool server");
    assert.ok(!(shell + config).includes(secret), "the phone does not get the token of Skynet's tools");

    // A message from the phone runs on the Mac, and the Mac's open chat shows it.
    const onMac = watch(chat, "one");
    const phoneShell = new Shell(phone);
    try {
      await createTurns({ connection: phone, shell: phoneShell }).send("one", { messageId: "from-phone", text: "[[say:answer for both]]" });
      await onMac.until(() => (onMac.reply().includes("answer for both") ? true : undefined), "the answer on the Mac");
    } finally {
      phoneShell.close();
      onMac.stop();
    }

    await chat.phoneAccess.revokeDevice(device.id);
    await until(() => now()?.devices.length === 0, "no device");
    await until(() => phone!.state === "closed", "the phone is signed out");
    assert.equal(chat.connectionState, "connected");
    await chat.phoneAccess.revokeAllDevices();
    assert.equal(chat.connectionState, "connected");
    assert.ok(!readFileSync(sidecar.logPath, "utf8").includes(codeOf(link.url)), "no code in the log");
  } finally {
    await phone?.close();
    await chat.close();
    await sidecar.stop();
  }
});

test("the network switch restarts T3 on the same port, and the open chat continues", { timeout: 180_000, skip: process.platform !== "darwin" && "needs macOS: Linux does not bind every address of a port while T3 listens on 127.0.0.1" }, async () => {
  const baseDir = makeBaseDir();
  const token = "k".repeat(43);
  const child = spawn(process.execPath, [join(adapterDir, "src/main.ts")], { stdio: ["pipe", "pipe", "pipe"], env: { PATH: process.env["PATH"], TMPDIR: process.env["TMPDIR"] } });
  let out = "";
  let log = "";
  child.stdout.on("data", (chunk) => (out += chunk));
  child.stderr.on("data", (chunk) => (log += chunk));
  const exited = new Promise((resolve) => child.once("exit", resolve));
  const listeners = () => {
    const pid = execFileSync("/usr/bin/pgrep", ["-P", String(child.pid)], { encoding: "utf8" }).trim();
    return execFileSync("/usr/sbin/lsof", ["-nP", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN", "-Fn"], { encoding: "utf8" }).split("\n").filter((line) => line.startsWith("n")).map((line) => line.slice(1));
  };
  try {
    // Skynet's web screens follow the switch on a port of their own. Nothing calls these two addresses here.
    const web = { pages: "http://127.0.0.1:1", api: "http://127.0.0.1:1", secret: "s".repeat(43) };
    child.stdin.write(`${JSON.stringify({ token, t3: sidecarOptions(baseDir), web })}\n`);
    await until(() => out.includes("\n"), `ready. ${log}`, 60_000);
    const { port } = JSON.parse(out) as { port: number };
    const post = async (path: string, args: unknown[]) => {
      const response = await fetch(`http://127.0.0.1:${port}/v1/${path}`, { method: "POST", headers: { authorization: `Bearer ${token}` }, body: JSON.stringify(args) });
      return { status: response.status, body: (await response.json()) as any };
    };
    const first = listeners();
    assert.match(first.join(), /^127\.0\.0\.1:481\d\d$/, "closed by default");
    const t3Port = first[0]!.split(":")[1];
    const screens = () => fetch(`http://127.0.0.1:${webPortOf(Number(t3Port))}/chat`).then((answer) => answer.status, () => "closed");
    assert.equal(await screens(), "closed", "no web screens by default");
    const folder = join(baseDir, "project");
    mkdirSync(folder);
    assert.equal((await post("threads/create", [{ id: "one", folder, title: "One", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" }])).status, 200);

    // The first start can lose its port to another program and try again. The switch must not.
    const beforeSwitch = log.length;
    const opened = await post("phoneAccess/setNetworkAccess", [true]);
    const open = listeners();
    const shown = await screens();
    const closed = await post("phoneAccess/setNetworkAccess", [false]);
    assert.equal(opened.status, 200, JSON.stringify(opened.body) + log);
    assert.deepEqual(open, [`*:${t3Port}`]);
    assert.equal(shown, 401, "a stranger gets the sign-in page");
    assert.equal(await screens(), "closed");
    assert.equal(closed.status, 200, JSON.stringify(closed.body) + log);
    assert.deepEqual(listeners(), [`127.0.0.1:${t3Port}`]);
    assert.doesNotMatch(log.slice(beforeSwitch), /Next start in/);

    await until(async () => (await post("turns/send", ["one", { messageId: "m1", text: "[[say:after the restart]]" }])).status === 200, "a message after the restart");
    await until(async () => JSON.stringify((await post("threads/get", ["one"])).body).includes('"role":"assistant"'), "an answer after the restart");
  } finally {
    child.stdin.end();
    await exited;
  }
});

test("the choice: closed by default, a start that fails gets the old one back, a policy keeps T3 on this computer", async () => {
  const folder = mkdtempSync(join(tmpdir(), "exposure-"));
  const file = join(folder, "skynet-phone-access.json");
  writeFileSync(file, "{broken");
  const exposure = new Exposure(folder);
  assert.deepEqual(exposure.sidecarOptions, { host: "127.0.0.1" });
  const port = (await exposure.choosePort())!;
  assert.equal(statSync(file).mode & 0o777, 0o600);

  // Only Tailscale here: no listener outside this computer in a test.
  const wanted = exposure.change({ tailscale: true, tailscalePort: 8443 }, port);
  await assert.rejects(exposure.change({ tailscale: false }, port), { code: "refused" });
  await exposure.restartAsked;
  exposure.started();
  exposure.starting();
  assert.deepEqual(exposure.sidecarOptions, { host: "127.0.0.1", tailscaleServePort: 8443 });
  assert.equal(exposure.failed(false), true);
  await assert.rejects(wanted, { reason: "not_started" });
  assert.deepEqual(exposure.choice, { network: false, tailscale: false, tailscalePort: 443 });
  assert.equal(exposure.failed(false), false, "a plain crash waits as before");

  const again = exposure.change({ tailscale: true }, port);
  await exposure.restartAsked;
  exposure.starting();
  assert.equal(exposure.failed(true), true);
  assert.deepEqual(exposure.sidecarOptions, { host: "127.0.0.1" });
  assert.equal(exposure.failed(true), false, "the policy refuses T3 itself");
  exposure.starting();
  exposure.started();
  await again;
  assert.equal(exposure.blocked, true);
  assert.equal(new Exposure(folder).choice.tailscale, true, "the choice stays");

  const other = createServer().listen(port, "127.0.0.1");
  await new Promise((resolve) => other.once("listening", resolve));
  try {
    const later = new Exposure(folder);
    assert.notEqual(await later.choosePort(), port);
    assert.equal(JSON.parse(readFileSync(file, "utf8")).port, port, "the saved port stays");
  } finally {
    other.close();
  }
});

test("a refusal that comes at once ends the watch with one error", () => {
  const refusal = new LocalChatError("refused", "no");
  const open = new Set<string>();
  const connection = {
    subscribe: (tag: string, _input: unknown, _onItem: unknown, onError: (error: LocalChatError) => void) => {
      open.add(tag);
      onError(refusal);
      return () => { open.delete(tag); };
    },
  };
  const errors: LocalChatError[] = [];
  const stop = createPhoneAccess({ connection } as never).watch(() => assert.fail(), (error) => errors.push(error));
  assert.deepEqual(errors, [refusal]);
  assert.equal(open.size, 0);
  stop();
});
