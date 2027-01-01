/** T3 Connect with the relay code of the pinned T3 source. The sign-in server, the tunnel service and the mail are fake, and all of it is on 127.0.0.1. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { connectConfig } from "../src/connect.ts";
import { openLocalChat, startSidecar, type ConnectState, type LocalChat, type Sidecar } from "../src/index.ts";
import { EMAIL_CODE, startFakeConnect } from "./fake-connect.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions, t3Dir } from "./harness.ts";
import { startRealRelay } from "./real-relay.ts";

async function until<T>(find: () => T | undefined | false | null | Promise<T | undefined | false | null>, what: string, ms = 60_000): Promise<T> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const value = await find();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(what);
}

/** Says what the tunnel program says when it works: T3 reads the public name from its `/config`. It opens no tunnel. */
const tunnelProgram = (hostFile: string) => `#!${process.execPath}
const { createServer } = require("node:http");
const { readFileSync } = require("node:fs");
if (/version/.test(process.argv[2])) {
  console.log("cloudflared version 2026.12.2 (built 2026-12-01-1200 UTC)");
  process.exit(0);
}
const server = createServer((request, response) => {
  const config = { config: { ingress: [{ hostname: readFileSync(${JSON.stringify(hostFile)}, "utf8"), service: "http://127.0.0.1" }] } };
  response.end(JSON.stringify(request.url === "/config" ? config : { status: 200, readyConnections: 1, connectorId: "fake" }));
}).listen(0, "127.0.0.1", () => {
  console.error("2026-12-01T12:00:00Z INF Starting metrics server on 127.0.0.1:" + server.address().port + "/metrics");
  console.error("2026-12-01T12:00:00Z INF Registered tunnel connection connIndex=0");
});
`;

/** Computers with their own T3, one relay for all of them, and a public address for the last one. */
async function office(t: TestContext, count: number) {
  const ends: Array<() => unknown> = [];
  // The last one that started ends first.
  t.after(async () => {
    for (const end of ends.reverse()) await end();
  });
  const bases = Array.from({ length: count }, makeBaseDir);
  const fake = await startFakeConnect(bases[0]!);
  ends.push(fake.close);
  const relay = await startRealRelay(fake);
  ends.push(relay.close);
  const program = join(bases[0]!, "cloudflared");
  const hostFile = join(bases[0]!, "tunnel-host");
  writeFileSync(program, tunnelProgram(hostFile));
  chmodSync(program, 0o755);
  const computers: Array<{ readonly chat: LocalChat; readonly sidecar: Sidecar; readonly base: string; now(): ConnectState }> = [];
  const states: ConnectState[] = [];
  for (const base of bases) {
    const options = sidecarOptions(base);
    const sidecar = await startSidecar({ ...options, env: { ...options.env, ...fake.env, T3CODE_CLOUDFLARED_PATH: program } });
    ends.push(() => sidecar.stop());
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(base, "state.json"), connect: connectConfig(fake.env)! });
    ends.push(() => chat.close());
    let last: ConnectState | undefined;
    chat.connect.watch((state) => (states.push(state), (last = state)), (error) => assert.fail(error));
    await until(() => last, "first state");
    computers.push({ chat, sidecar, base, now: () => last! });
  }
  const tunnel = await fake.tunnel(computers.at(-1)!.sidecar.httpBaseUrl);
  ends.push(tunnel.stop);
  relay.leadTo(tunnel.address);
  writeFileSync(hostFile, new URL(tunnel.address).host);
  for (let at = 1; at <= count; at += 1) relay.context.identity.addUser("user-1", { email: "person@example.invalid", sessionToken: "session-user-1", oauthToken: `access-${at}` });
  fake.allow();
  const signIn = async ({ chat, now }: (typeof computers)[number]) => {
    await chat.connect.signIn();
    await until(() => now().signIn.status === "signed_in", "signed in");
  };
  return { fake, relay, tunnel, computers, states, signIn };
}

test("computers of one account find each other by sign-in alone, and the other computer decides", { timeout: 300_000 }, async (t) => {
  const { fake, relay, tunnel, computers, states, signIn } = await office(t, 2);
  const [{ chat: here, now: hereNow }, { chat: there, now: thereNow, base: thereBase }] = computers as [(typeof computers)[0], (typeof computers)[0]];
  relay.context.identity.addUser("user-2", { email: "other@example.invalid", sessionToken: "session-user-2", oauthToken: "unused" });
  fake.accounts.set("other@example.invalid", "session-user-2");
  assert.deepEqual(hereNow().emailSignIn, { status: "off" });
  assert.equal(fake.requests.length, 0, "nothing is sent before the user acts");

  // The other computer turns its address on. The relay code checks its proof, makes the tunnel and lists it.
  await signIn(computers[1]!);
  await there.connect.setAccess({ tunnel: true, publish: false });
  assert.equal(thereNow().link!.tunnel, true);
  await signIn(computers[0]!);
  const { id } = await until(() => hereNow().computers?.find((one) => !one.here), "the other computer in the list");

  // The device sign-in alone opens no computer.
  await assert.rejects(here.connect.connectComputer(id, "full-access"), { reason: "email_sign_in" });
  await assert.rejects(here.connect.confirmEmailCode(EMAIL_CODE), { reason: "email_sign_in" });
  await assert.rejects(here.connect.sendEmailCode("nobody"), { code: "invalid" });
  await assert.rejects(here.connect.sendEmailCode("nobody@example.invalid"), { reason: "no_account" });

  // A person with another account gets nothing.
  await here.connect.sendEmailCode("other@example.invalid");
  await here.connect.confirmEmailCode(EMAIL_CODE);
  await assert.rejects(here.connect.connectComputer(id, "full-access"), { reason: "other_account" });
  assert.deepEqual(await here.computerLinks.list(), []);

  await here.connect.sendEmailCode(" person@example.invalid ");
  assert.deepEqual(hereNow().emailSignIn, { status: "code_sent", email: "person@example.invalid" });
  await assert.rejects(here.connect.confirmEmailCode("111111"), { reason: "wrong_code" });
  await here.connect.confirmEmailCode("424 242");
  assert.deepEqual(hereNow().emailSignIn, { status: "signed_in", email: "person@example.invalid" });

  // The other computer wants to approve each new device. Nothing is linked until it does.
  await there.connect.setDeviceApproval(true);
  await until(() => thereNow().approveDevices, "approval is on");
  const waiting = await here.connect.connectComputer(id, "full-access");
  assert.equal(waiting.status, "waiting");
  assert.deepEqual(await here.computerLinks.list(), []);
  const device = await until(() => thereNow().waiting[0], "the request at the other computer");
  assert.equal(device.code, (waiting as { code: string }).code, "both screens show one code");
  assert.deepEqual(await here.connect.connectComputer(id, "full-access"), waiting, "a second try asks for the same approval");
  await there.connect.approveDevice(device.id);

  const linked = await here.connect.connectComputer(id, "full-access");
  assert.equal(linked.status, "connected");
  assert.equal((await here.computerLinks.list())[0]!.environmentId, id);
  await there.threads.create({ id: "over", folder: thereBase, title: "Over the tunnel", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  await until(() => here.computerLinks.chats(id).then((list) => JSON.stringify(list).includes("Over the tunnel"), () => false), "chat of the other computer");
  await here.computerLinks.disconnect(id);

  // No way to the other computer: a plain reason, and no link.
  await tunnel.stop();
  await assert.rejects(here.connect.connectComputer(id, "full-access"), { reason: "computer_offline" });
  await tunnel.start();

  // The end of the sign-in ends the second one too, and tells the sign-in server.
  await here.connect.signOut();
  assert.deepEqual(hereNow().emailSignIn, { status: "off" });
  await assert.rejects(here.connect.connectComputer(id, "full-access"), { reason: "signed_out" });
  await until(() => fake.paths().some((path) => /^POST \/v1\/client\/sessions\/sess_\d+\/remove$/.test(path)), "the session ends at the sign-in server");

  await there.connect.setAccess({ tunnel: false, publish: false });
  const left = await fetch(`${fake.origin}/v1/environments`, { headers: { authorization: "Bearer access-1" } }).then((answer) => answer.json());
  assert.deepEqual(left, { environments: [] }, "the relay forgot the computer");

  const seen = JSON.stringify(states);
  for (const secret of ["access-", "session-user", "client-", "sess_", "sia_", EMAIL_CODE]) assert.ok(!seen.includes(secret), secret);
});

test("a webhook, a held webhook and a guest reach this computer through the relay and its tunnel", { timeout: 300_000 }, async (t) => {
  const { fake, relay, tunnel, computers, signIn } = await office(t, 1);
  const { chat, now, base } = computers[0]!;
  await signIn(computers[0]!);
  await chat.connect.setAccess({ tunnel: true, publish: false, holdWebhooks: true });
  assert.equal(now().link!.holdWebhooks, true);

  const saved = await chat.schedules.save({
    title: "Hook", prompt: "[[say:{{body.name}}]]", enabled: true, folder: base, chatId: null, destination: "new_thread", sendMode: "queue", workspace: { type: "root" },
    model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required", interactionMode: "default", gateScript: null, rule: { type: "webhook", signature: null, maxAgeMinutes: null },
  });
  assert.equal(saved.webhook!.public, true);
  assert.ok(saved.webhook!.url.startsWith(`${fake.origin}/v1/hooks/`), "the address is the relay's");
  const post = (name: string) => fetch(saved.webhook!.url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) });
  const bodies = async () => JSON.stringify(await Promise.all((await chat.schedules.deliveries(saved.id)).map(async ({ id }) => (await chat.schedules.delivery(saved.id, id)).body)));
  assert.equal((await post("Ada")).status, 202);
  await until(async () => (await bodies()).includes("Ada"), "the request at this computer");

  // While no one is at the end of the tunnel, the relay keeps the request and gives it later.
  await tunnel.stop();
  assert.ok((await post("Grace")).ok, "the relay took it");
  assert.ok(!(await bodies()).includes("Grace"));
  await tunnel.start();
  const inbox = new URL(saved.webhook!.url).pathname.split("/")[3];
  await until(async () => (await relay.run(relay.context.drainHookInbox(inbox)), (await bodies()).includes("Grace")), "the kept request");

  await chat.threads.create({ id: "shared", folder: base, title: "For a guest", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  await chat.guestLinks.setEnabled(true);
  const { url } = await chat.guestLinks.create("shared");
  const { origin, pathname, hash } = new URL(url);
  assert.deepEqual([origin, pathname], [tunnel.address, "/guest"]);
  const redeem = (credential: string, from = origin) => fetch(`${origin}/api/guest/redeem`, { method: "POST", headers: { "content-type": "application/json", origin: from }, body: JSON.stringify({ credential, name: "Guest" }) });
  assert.ok(!(await redeem("s1.wrong")).ok, "a stranger gets nothing");
  const joined = await redeem(hash.slice(1));
  assert.equal(joined.status, 204);
  await until(async () => (await chat.guestLinks.overview()).links[0]?.guestName === "Guest", "the guest");

  // The switch off: no address, so nothing from outside comes in.
  await chat.connect.setAccess({ tunnel: false, publish: false });
  assert.equal(now().link, null);
  assert.ok(!(await post("Late")).ok);
  await assert.rejects(chat.guestLinks.create("shared"), { reason: "connect_unavailable" });
});

test("the patch for Skynet's own copy of the relay fits the pinned T3 source: a small database, and no mail in the name of T3", (t) => {
  const copy = mkdtempSync(join(tmpdir(), "relay-patch-"));
  t.after(() => rmSync(copy, { recursive: true, force: true }));
  const files = ["infra/relay/src/db.ts", "infra/relay/src/accounts/AccountDeletion.ts"];
  for (const file of files) cpSync(join(t3Dir, file), join(copy, file));
  execFileSync("git", ["apply", join(import.meta.dirname, "../relay/own-copy.patch")], { cwd: copy, env: { ...process.env, GIT_CEILING_DIRECTORIES: tmpdir() } });
  const [database, deletion] = files.map((file) => readFileSync(join(copy, file), "utf8"));
  assert.match(database!, /clusterSize: "PS_10",/);
  assert.match(database!, /replicas: 0,/);
  // The mail goes only to an address that the deletion stored.
  assert.doesNotMatch(deletion!, /notifyEmail: input\.notifyEmail/);
});
