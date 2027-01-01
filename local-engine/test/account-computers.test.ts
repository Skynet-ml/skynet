/** The computers of a T3 Connect account, those that ask to join it, and a computer that is used through its public address. All of it is fake and on 127.0.0.1. */
import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import { connectConfig, createConnect } from "../src/connect.ts";
import { openLocalChat, startSidecar, type ConnectState, type LocalChat, type Sidecar } from "../src/index.ts";
import { WS_METHODS } from "../src/t3.ts";
import { EMAIL_CODE, startFakeConnect } from "./fake-connect.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

async function until<T>(find: () => T | undefined | false | null | Promise<T | undefined | false | null>, what: string, ms = 60_000): Promise<T> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const value = await find();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(what);
}

/** The rules of an organization, if it has some. */
let limits: { connect?: boolean; linkedEnvironments?: boolean } | null = null;

/** What T3 was asked about links, and its slow answer to a new link. */
let linkCalls: { method: string; input: unknown }[] = [];
let linkAnswer: Promise<unknown> | undefined;

const config = () => ({ environment: { environmentId: "env-here" }, ...(limits && { managedPolicy: { limits } }) });

/** T3 on this computer, as far as this part asks it. */
const connection = {
  http: { baseUrl: "http://127.0.0.1:1", authorization: "x" },
  call: async (method: string, input: unknown) => {
    if (method === WS_METHODS.peerLinksLink || method === WS_METHODS.peerLinksUnlink) linkCalls.push({ method, input });
    if (method === WS_METHODS.peerLinksLink) return linkAnswer;
    if (method === WS_METHODS.peerLinksUnlink) return { removed: true, endedThere: true };
    return config();
  },
  subscribe(method: string, _input: unknown, onItem: (item: unknown) => void) {
    queueMicrotask(() =>
      onItem(
        method === WS_METHODS.subscribeServerConfig
          ? { type: "snapshot", config: { settings: { requireConnectDeviceApproval: false } } }
          : { type: "snapshot", payload: { clientSessions: [], pairingLinks: [] } },
      ),
    );
    return () => {};
  },
} as never;

const computer = (environmentId: string, httpBaseUrl: string, providerKind = "cloudflare_tunnel") => ({ environmentId, label: `Name ${environmentId}`, endpoint: { httpBaseUrl, wsBaseUrl: "wss://x.invalid", providerKind }, linkedAt: "2027-01-01T00:00:00.000Z" });

const newKey = () => generateKeyPairSync("ed25519").publicKey.export({ type: "spki", format: "pem" }).toString();

function joinRequest(id: string, key = newKey(), change: object = {}) {
  return {
    requestId: id, status: "pending", environmentId: `env-${id}`, environmentPublicKey: key, hostKeyThumbprint: hostKeyThumbprint(key)!, managedTunnelsEnabled: true,
    reported: { hostName: "build-box", platform: "linux", arch: "x64", version: "1.2.3" }, observed: { country: "DE", city: "Berlin", asOrganization: "Hosting" },
    createdAt: new Date().toISOString(), lastSeenAt: new Date().toISOString(), expiresAt: new Date(Date.now() + 60_000).toISOString(), decidedAt: null, ...change,
  };
}

async function signedIn(t: { mock: { method: typeof import("node:test").mock.method }; after(work: () => unknown): void }) {
  const folder = makeBaseDir();
  const fake = await startFakeConnect(folder);
  const real = globalThis.fetch;
  t.mock.method(globalThis, "fetch", async (input: string, init: RequestInit) =>
    String(input).startsWith("http://127.0.0.1:1/") ? Response.json({ linked: false, cloudUserId: null, relayUrl: null, relayIssuer: null, publishAgentActivity: false }) : real(input, init),
  );
  const file = join(folder, "skynet-connect.json");
  writeFileSync(file, JSON.stringify({ token: { access: "account-key", refresh: "refresh-key", expiresAt: Date.now() + 3_600_000, account: "a" } }));
  const connect = createConnect({ connection }, connectConfig(fake.env), file);
  const states: ConnectState[] = [];
  t.after(async () => {
    connect.close();
    await fake.close();
  });
  return { fake, api: connect.api, states, now: () => states.at(-1), watch: () => connect.api.watch((state) => states.push(state), (error) => assert.fail(error)) };
}

/** Keeps one answer of the service back until the test opens it. */
function hold(fake: Awaited<ReturnType<typeof startFakeConnect>>, key: string) {
  const before = fake.paths().filter((path) => path === key).length;
  let open!: (answer: { body: unknown }) => void;
  const answer = new Promise<{ body: unknown }>((resolve) => (open = resolve));
  fake.answers.set(key, () => answer);
  return { asked: () => until(() => fake.paths().filter((path) => path === key).length > before, key), open: (body: unknown) => (fake.answers.delete(key), open({ body })) };
}

test("the account's computers are listed, and the end of the sign-in removes them", async (t) => {
  const { fake, api, states, now, watch } = await signedIn(t);
  fake.answers.set("GET /v1/environments", {
    body: { environments: [computer("env-here", "https://here.invalid/"), computer("env-b", "https://b.invalid/path"), computer("env-c", "http://127.0.0.1:1", "manual"), computer("env-d", "http://plain.invalid"), { label: "broken" }] },
  });
  assert.equal(fake.requests.length, 0, "nobody looks, so nothing is asked");
  watch();
  const { computers } = await until(() => now()?.computers && now(), "computers");
  assert.deepEqual(computers!.map(({ id, address, here }) => [id, address, here]), [["env-here", "https://here.invalid", true], ["env-b", "https://b.invalid", false], ["env-c", null, false], ["env-d", null, false]]);
  assert.ok(fake.requests.every(({ token }) => token === "account-key"));
  await api.signOut();
  assert.equal(now()!.computers, null);
  assert.ok(!JSON.stringify(states).includes("account-key"));
});

test("a list that comes after the sign-out is dropped", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  let answer = () => {};
  const late = new Promise<void>((resolve) => (answer = resolve));
  fake.answers.set("GET /v1/environments", async () => (await late, { body: { environments: [computer("env-b", "https://b.invalid")] } }));
  watch();
  await until(() => fake.paths().includes("GET /v1/environments"), "question");
  await api.signOut();
  answer();
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal(now()!.computers, null);
  assert.equal(now()!.signIn.status, "signed_out");
});

test("a computer joins only with the key whose code the user saw", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  const good = joinRequest("hr_aaaaaaaaaaaaaaaaaaaa");
  const wrong = { ...joinRequest("hr_bbbbbbbbbbbbbbbbbbbb"), hostKeyThumbprint: good.hostKeyThumbprint };
  const old = joinRequest("hr_cccccccccccccccccccc", newKey(), { expiresAt: new Date(0).toISOString() });
  const list = (...requests: object[]) => fake.answers.set("GET /v1/client/host-requests", { body: { requests } });
  list(good, wrong, old);
  const stop = watch();
  const [first, second, ...rest] = (await until(() => (now()?.joining.length ? now() : undefined), "requests")).joining;
  assert.equal(rest.length, 0, "an expired one does not ask any more");
  assert.match(first!.code!, /\S{4}/);
  assert.deepEqual([first!.name, first!.system, first!.version, first!.seenFrom, first!.waits], ["build-box", "linux x64", "1.2.3", "Berlin, DE · Hosting", true]);
  assert.equal(second!.code, null, "a key that does not fit has no code");

  const posts = () => fake.requests.filter(({ method }) => method === "POST");
  await assert.rejects(api.allowJoin(second!.id, "ANY"), { reason: "changed" });
  await assert.rejects(api.allowJoin("hr_unknown", first!.code!), { code: "not_found" });
  await assert.rejects(api.allowJoin(first!.id, ""), { code: "invalid" });
  assert.equal(posts().length, 0);

  // The service gives another key under the same id after the user saw the code.
  list(joinRequest(good.requestId));
  stop();
  watch();
  await until(() => now()!.joining[0]?.code !== first!.code, "other key");
  await assert.rejects(api.allowJoin(good.requestId, first!.code!), { reason: "changed" });
  assert.equal(posts().length, 0);

  list({ ...good, status: "approved" });
  await assert.rejects(api.rejectJoin(""), { code: "invalid" });
  const { code } = now()!.joining[0]!;
  await api.allowJoin(good.requestId, code!);
  assert.equal(posts()[0]!.path, `/v1/client/host-requests/${good.requestId}/approve`);
  assert.ok(posts()[0]!.body["hostKeyThumbprint"] && posts()[0]!.body["hostKeyThumbprint"] !== good.hostKeyThumbprint);
  await until(() => now()!.joining[0]?.waits === false, "allowed");
  await assert.rejects(api.rejectJoin(good.requestId), { code: "not_found" });
});

test("a rejected computer leaves the list, and a refusal of the service keeps it", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  const one = joinRequest("hr_aaaaaaaaaaaaaaaaaaaa");
  fake.answers.set("GET /v1/client/host-requests", { body: { requests: [one] } });
  fake.answers.set(`POST /v1/client/host-requests/${one.requestId}/reject`, { status: 503, body: {} });
  watch();
  await until(() => now()?.joining.length, "request");
  await assert.rejects(api.rejectJoin(one.requestId), { reason: "service" });
  assert.equal(now()!.joining.length, 1);
  fake.answers.delete(`POST /v1/client/host-requests/${one.requestId}/reject`);
  fake.answers.set("GET /v1/client/host-requests", { body: { requests: [] } });
  await api.rejectJoin(one.requestId);
  assert.equal(now()!.joining.length, 0);
});

test("a request that expires leaves the list, also when the service gives no new list", async (t) => {
  const { fake, now, watch } = await signedIn(t);
  fake.answers.set("GET /v1/client/host-requests", { body: { requests: [joinRequest("hr_aaaaaaaaaaaaaaaaaaaa", newKey(), { expiresAt: new Date(Date.now() + 1_500).toISOString() })] } });
  const stop = watch();
  await until(() => now()?.joining.length, "request");
  fake.answers.set("GET /v1/client/host-requests", { status: 503, body: {} });
  await new Promise((resolve) => setTimeout(resolve, 1_600));
  stop();
  watch();
  await until(() => now()!.joining.length === 0, "end of the request");
});

test("an answer for an email sign-in that ended in the meantime counts for nothing", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  fake.accounts.set("second@example.invalid", "session-user-2");
  watch();
  await until(now, "first state");
  const held = (key: string) => hold(fake, key);

  // The first email is slow, and the user types another one.
  const slow = held("POST /v1/client/sign_ins");
  const first = assert.rejects(api.sendEmailCode("person@example.invalid"), { reason: "email_sign_in" });
  await slow.asked();
  fake.answers.delete("POST /v1/client/sign_ins");
  await api.sendEmailCode("second@example.invalid");
  slow.open({ response: { id: "sia_9", supported_first_factors: [{ strategy: "email_code", email_address_id: "x" }] } });
  await first;
  assert.deepEqual(now()!.emailSignIn, { status: "code_sent", email: "second@example.invalid" });

  // The user signs out while the code is on its way.
  const late = held("POST /v1/client/sign_ins/sia_1/attempt_first_factor");
  const second = assert.rejects(api.confirmEmailCode(EMAIL_CODE), { reason: "email_sign_in" });
  await late.asked();
  await api.signOut();
  late.open({ response: { status: "complete", created_session_id: "sess_1" } });
  await second;
  assert.deepEqual(now()!.emailSignIn, { status: "off" });
  // The sign-in server made a session that nobody uses.
  await until(() => fake.paths().includes("POST /v1/client/sessions/sess_1/remove"), "the end of the late session");
});

test("a new code request while the code is checked ends the session of the old one", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  watch();
  await until(now, "first state");
  await api.sendEmailCode("person@example.invalid");
  const late = hold(fake, "POST /v1/client/sign_ins/sia_1/attempt_first_factor");
  const first = assert.rejects(api.confirmEmailCode(EMAIL_CODE), { reason: "email_sign_in" });
  await late.asked();
  await api.sendEmailCode("person@example.invalid");
  late.open({ response: { status: "complete", created_session_id: "sess_old" } });
  await first;
  await until(() => fake.paths().includes("POST /v1/client/sessions/sess_old/remove"), "the end of the old session");
  assert.equal(now()!.emailSignIn.status, "code_sent");
});

test("a sign-out or another email while a computer connects leaves no link", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  t.after(() => void (linkAnswer = undefined));
  watch();
  await until(now, "first state");
  const wellKnown = "GET /.well-known/t3/environment";
  const ready = async () => {
    linkCalls = [];
    linkAnswer = Promise.resolve({ environmentId: "env-b", label: "Name env-b" });
    await api.sendEmailCode("person@example.invalid");
    await api.confirmEmailCode(EMAIL_CODE);
    fake.answers.set("POST /v1/client/dpop-token", { body: { access_token: "relay-key" } });
    fake.answers.set("POST /v1/environments/env-b/connect", { body: { environmentId: "env-b", endpoint: { httpBaseUrl: fake.origin }, credential: "one-time" } });
    fake.answers.set("POST /oauth/token", { body: { access_token: "computer-key" } });
    fake.answers.set("POST /api/auth/pairing-token", { body: { credential: "link-code" } });
    fake.answers.set(wellKnown, { body: { environmentId: "env-b" } });
  };
  await ready();
  assert.deepEqual(await api.connectComputer("env-b", "full-access"), { status: "connected", name: "Name env-b" });
  assert.deepEqual(linkCalls.map(({ method }) => method), [WS_METHODS.peerLinksLink]);

  const otherEmail = () => api.sendEmailCode("person@example.invalid");
  for (const end of [otherEmail, api.signOut]) {
    // The last look at the other computer is slow. T3 gets no code.
    await ready();
    const code = hold(fake, "POST /api/auth/pairing-token");
    let connecting = assert.rejects(api.connectComputer("env-b", "full-access"), { reason: "email_sign_in" });
    await code.asked();
    const look = hold(fake, wellKnown);
    code.open({ credential: "link-code" });
    await look.asked();
    await end();
    look.open({ environmentId: "env-b" });
    await connecting;
    assert.deepEqual(linkCalls, []);
    if (end === api.signOut) break;

    // T3 makes the link, and the answer comes too late.
    await ready();
    let linked!: (link: unknown) => void;
    linkAnswer = new Promise((resolve) => (linked = resolve));
    connecting = assert.rejects(api.connectComputer("env-b", "full-access"), { reason: "email_sign_in" });
    await until(() => linkCalls.length, "question to T3");
    await end();
    linked({ environmentId: "env-b", label: "Name env-b" });
    await connecting;
    assert.deepEqual(linkCalls.at(-1), { method: WS_METHODS.peerLinksUnlink, input: { environmentId: "env-b" } });
  }
});

test("the email sign-in says why it stops, and an ended session asks for a new one", async (t) => {
  const { fake, api, now, watch } = await signedIn(t);
  watch();
  await until(now, "first state");
  fake.answers.set("POST /v1/client/sign_ins", { body: { response: { id: "sia_1", supported_first_factors: [{ strategy: "password" }] } } });
  await assert.rejects(api.sendEmailCode("person@example.invalid"), { reason: "more_steps" });
  fake.answers.set("POST /v1/client/sign_ins", { status: 500, body: {} });
  await assert.rejects(api.sendEmailCode("person@example.invalid"), { reason: "service" });
  fake.answers.clear();

  await api.sendEmailCode("person@example.invalid");
  const attempt = "POST /v1/client/sign_ins/sia_1/attempt_first_factor";
  fake.answers.set(attempt, { body: { response: { status: "needs_second_factor" } } });
  await assert.rejects(api.confirmEmailCode(EMAIL_CODE), { reason: "more_steps" });
  fake.answers.set(attempt, { status: 422, body: { errors: [{ code: "verification_expired" }] } });
  await assert.rejects(api.confirmEmailCode(EMAIL_CODE), { reason: "code_ended" });
  fake.answers.clear();
  await api.confirmEmailCode(EMAIL_CODE);

  // A relay that names a plain or another address gets no key of this computer.
  fake.answers.set("POST /v1/client/dpop-token", { body: { access_token: "relay-key" } });
  for (const body of [
    { environmentId: "env-b", endpoint: { httpBaseUrl: "http://plain.invalid" }, credential: "one-time" },
    { environmentId: "env-x", endpoint: { httpBaseUrl: fake.origin }, credential: "one-time" },
  ]) {
    fake.answers.set("POST /v1/environments/env-b/connect", { body });
    await assert.rejects(api.connectComputer("env-b", "full-access"), { reason: "service" });
  }
  // Another computer answers at the address.
  fake.answers.set("POST /v1/environments/env-b/connect", { body: { environmentId: "env-b", endpoint: { httpBaseUrl: fake.origin }, credential: "one-time" } });
  await assert.rejects(api.connectComputer("env-b", "full-access"), { reason: "computer_offline" });
  assert.ok(!fake.requests.some(({ text }) => text.includes("one-time")));
  await assert.rejects(api.connectComputer("env-b", "everything" as never), { code: "invalid" });

  fake.answers.set("POST /v1/client/sessions/sess_1/tokens/t3-relay", { status: 401, body: {} });
  await assert.rejects(api.connectComputer("env-b", "full-access"), { reason: "email_sign_in" });
  assert.deepEqual(now()!.emailSignIn, { status: "off" });
});

test("a link code with the public address uses the computer through the tunnel, also after a break", { timeout: 240_000 }, async () => {
  const [hereBase, thereBase] = [makeBaseDir(), makeBaseDir()];
  const fake = await startFakeConnect(hereBase);
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  let tunnel: Awaited<ReturnType<typeof fake.tunnel>> | undefined;
  try {
    for (const base of [hereBase, thereBase]) {
      const options = sidecarOptions(base);
      const sidecar = await startSidecar({ ...options, env: { ...options.env, NODE_EXTRA_CA_CERTS: fake.env.NODE_EXTRA_CA_CERTS } });
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
    }
    const [here, there] = chats as [LocalChat, LocalChat];
    tunnel = await fake.tunnel(sidecars[1]!.httpBaseUrl);
    const { code } = await there.computerLinks.invite({ address: tunnel.address, access: "full-access" });
    const { environmentId } = await here.computerLinks.connect(code);
    const linked = async () => (await here.computerLinks.list()).find((one) => one.environmentId === environmentId);
    assert.equal((await linked())!.address.replace(/\/$/, ""), tunnel.address);
    await there.threads.create({ id: "over", folder: thereBase, title: "Over the tunnel", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
    const seen = () => here.computerLinks.chats(environmentId).then((list) => JSON.stringify(list).includes("Over the tunnel"), () => false);
    await until(seen, "chat of the other computer");

    await tunnel.stop();
    assert.equal(await seen(), false, "no way, no chats");
    await tunnel.start();
    await until(seen, "chats after the break");

    await here.computerLinks.disconnect(environmentId);
    assert.equal(await linked(), undefined);
    assert.equal(await seen(), false);
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
    await tunnel?.stop();
    await fake.close();
  }
});

test("an organization that forbids the service or linked computers stops the sign-in by email before anything is sent", async (t) => {
  const { fake, api } = await signedIn(t);
  t.after(() => void (limits = null));
  for (limits of [{ connect: false }, { linkedEnvironments: false }]) {
    await assert.rejects(api.sendEmailCode("person@example.invalid"), { code: "refused", reason: "disabled" });
    await assert.rejects(api.connectComputer("env-b", "read-only"), { code: "refused", reason: "disabled" });
  }
  assert.deepEqual(fake.requests, []);
});
