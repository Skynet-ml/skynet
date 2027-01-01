/** The computers of a T3 Connect account, those that ask to join it, and a computer that is used through its public address. All of it is fake and on 127.0.0.1. */
import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import { connectConfig, createConnect } from "../src/connect.ts";
import { LocalChatError, openLocalChat, startSidecar, type ConnectState, type LocalChat, type Sidecar } from "../src/index.ts";
import { linkedEngines } from "../src/linked-engine.ts";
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
let unlinkFails = false;
/** False: the other computer is offline, so T3 cannot end the access there. */
let endedThere = true;
/** What T3 finds to remove. */
let removed = true;
/** The links that T3 has before. */
let links: { environmentId: string; status: string }[] = [];

const config = () => ({ environment: { environmentId: "env-here" }, ...(limits && { managedPolicy: { limits } }) });

/** T3 on this computer, as far as this part asks it. */
const connection = {
  http: { baseUrl: "http://127.0.0.1:1", authorization: "x" },
  onState: () => () => {},
  call: async (method: string, input: unknown) => {
    if (method === WS_METHODS.peerLinksLink || method === WS_METHODS.peerLinksUnlink) linkCalls.push({ method, input });
    if (method === WS_METHODS.peerLinksLink) return linkAnswer;
    if (method === WS_METHODS.peerLinksUnlink) {
      if (unlinkFails) throw new LocalChatError("disconnected", "T3 did not answer.");
      return { removed, endedThere };
    }
    if (method === WS_METHODS.peerLinksList) return { links };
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

const WELL_KNOWN = "GET /.well-known/t3/environment";

/** Signed in by email, and the service and env-b answer all that a link needs. */
async function readyToConnect(t: Parameters<typeof signedIn>[0]) {
  const one = await signedIn(t);
  t.after(() => void ((linkAnswer = undefined), (unlinkFails = false), (endedThere = true), (removed = true), (links = [])));
  one.watch();
  await until(one.now, "first state");
  linkCalls = [];
  linkAnswer = Promise.resolve({ environmentId: "env-b", label: "Name env-b" });
  await one.api.sendEmailCode("person@example.invalid");
  await one.api.confirmEmailCode(EMAIL_CODE);
  one.fake.answers.set("POST /v1/client/dpop-token", { body: { access_token: "relay-key" } });
  one.fake.answers.set("POST /v1/environments/env-b/connect", { body: { environmentId: "env-b", endpoint: { httpBaseUrl: one.fake.origin }, credential: "one-time" } });
  one.fake.answers.set("POST /oauth/token", { body: { access_token: "computer-key" } });
  one.fake.answers.set("POST /api/auth/pairing-token", { body: { credential: "link-code" } });
  one.fake.answers.set(WELL_KNOWN, { body: { environmentId: "env-b" } });
  return { ...one, connect: () => one.api.connectComputer("env-b", "full-access") };
}
type Ready = Awaited<ReturnType<typeof readyToConnect>>;

/** T3 makes the link, and the answer comes after `end`, or never with `lost`. */
async function endBeforeTheLink({ connect }: Ready, reason: string, end: () => Promise<unknown>, lost?: LocalChatError) {
  let linked!: (link: unknown) => void;
  let fail!: (error: unknown) => void;
  linkAnswer = new Promise((resolve, reject) => ([linked, fail] = [resolve, reject]));
  const connecting = assert.rejects(connect(), { reason });
  await until(() => linkCalls.length, "question to T3");
  await end();
  if (lost) fail(lost);
  else linked({ environmentId: "env-b", label: "Name env-b" });
  await connecting;
  assert.deepEqual(linkCalls.at(-1), { method: WS_METHODS.peerLinksUnlink, input: { environmentId: "env-b" } });
}

test("a computer connects, and a direct call does not replace a link that works", async (t) => {
  const { connect } = await readyToConnect(t);
  const recover = t.mock.method(linkedEngines(connection), "recover", () => {});
  links = [{ environmentId: "env-a", status: "reachable" }, { environmentId: "env-b", status: "expired" }];
  assert.deepEqual(await connect(), { status: "connected", name: "Name env-b" });
  assert.equal(recover.mock.callCount(), 1, "an unfinished import there can end now");
  assert.deepEqual(linkCalls.map(({ method }) => method), [WS_METHODS.peerLinksLink]);
  for (const status of ["reachable", "unreachable"]) {
    links = [{ environmentId: "env-b", status }];
    await assert.rejects(connect(), { reason: "already_linked" });
  }
  assert.equal(linkCalls.length, 1);
});

test("a link that another window makes during the connection is not replaced", async (t) => {
  const { fake, connect } = await readyToConnect(t);
  const code = hold(fake, "POST /api/auth/pairing-token");
  const connecting = assert.rejects(connect(), { reason: "already_linked" });
  await code.asked();
  links = [{ environmentId: "env-b", status: "reachable" }];
  code.open({ credential: "link-code" });
  await connecting;
  assert.deepEqual(linkCalls, []);
});

test("a sign-out or another email while a computer connects leaves no link", async (t) => {
  const ends = {
    "another email": ({ api }: Ready) => api.sendEmailCode("person@example.invalid"),
    "a sign-out": ({ api }: Ready) => api.signOut(),
  };
  for (const [name, end] of Object.entries(ends)) {
    await t.test(`${name} during the last look at the other computer`, async (t) => {
      const ready = await readyToConnect(t);
      const code = hold(ready.fake, "POST /api/auth/pairing-token");
      const connecting = assert.rejects(ready.connect(), { reason: "email_sign_in" });
      await code.asked();
      const look = hold(ready.fake, WELL_KNOWN);
      code.open({ credential: "link-code" });
      await look.asked();
      await end(ready);
      look.open({ environmentId: "env-b" });
      await connecting;
      assert.deepEqual(linkCalls, []);
    });
    await t.test(`${name} before T3 answers`, async (t) => {
      const ready = await readyToConnect(t);
      await endBeforeTheLink(ready, "email_sign_in", () => end(ready));
    });
  }
});

test("a sign-out counts at once, also while another change runs", async (t) => {
  const ready = await readyToConnect(t);
  const { fake, api, now } = ready;
  const challenge = hold(fake, "POST /v1/client/environment-link-challenges");
  fake.answers.set("POST /v1/client/environment-links", { status: 500, body: {} });
  const change = assert.rejects(api.setAccess({ tunnel: false, publish: true }), { reason: "service" });
  await challenge.asked();
  let out!: Promise<void>;
  await endBeforeTheLink(ready, "email_sign_in", async () => void (out = api.signOut()));
  // A sign-in by email that starts during the wait ends too.
  await api.sendEmailCode("person@example.invalid");
  await api.confirmEmailCode(EMAIL_CODE);
  challenge.open({});
  await change;
  await out;
  assert.deepEqual(now()!.emailSignIn, { status: "off" });
  assert.deepEqual(now()!.signIn, { status: "signed_out" });
});

test("a link that cannot be undone is not hidden", async (t) => {
  const ready = await readyToConnect(t);
  unlinkFails = true;
  await endBeforeTheLink(ready, "link_stays", ready.api.signOut);
});

test("an undo that the other computer did not hear of says so", async (t) => {
  const ready = await readyToConnect(t);
  endedThere = false;
  await endBeforeTheLink(ready, "not_ended_there", ready.api.signOut);
});

test("a lost answer of T3 during a sign-out leaves no hidden link", async (t) => {
  const lost = new LocalChatError("disconnected", "T3 closed the connection.");
  const cases = {
    "the link is removed": ["email_sign_in", () => {}],
    "T3 made no link": ["email_sign_in", () => ([removed, endedThere] = [false, false])],
    "the other computer is offline": ["not_ended_there", () => (endedThere = false)],
    "T3 does not answer": ["link_stays", () => (unlinkFails = true)],
  } as const;
  for (const [name, [reason, prepare]] of Object.entries(cases)) {
    await t.test(name, async (t) => {
      const ready = await readyToConnect(t);
      prepare();
      await endBeforeTheLink(ready, reason, ready.api.signOut, lost);
    });
  }
});

test("a failed link removes nothing when the sign-in goes on, or when T3 refused it", async (t) => {
  const ready = await readyToConnect(t);
  const refused = new LocalChatError("refused", "no", { t3Tag: "PeerLinkError", cause: { reason: "pairing_rejected" } });
  for (const [error, expected, end] of [
    [new LocalChatError("disconnected", "T3 closed the connection."), { code: "disconnected" }, async () => {}],
    [refused, { reason: "code_refused" }, ready.api.signOut],
  ] as const) {
    let fail!: (error: unknown) => void;
    linkAnswer = new Promise((_resolve, reject) => (fail = reject));
    linkCalls = [];
    const connecting = assert.rejects(ready.connect(), expected);
    await until(() => linkCalls.length, "question to T3");
    await end();
    fail(error);
    await connecting;
    assert.deepEqual(linkCalls.map(({ method }) => method), [WS_METHODS.peerLinksLink]);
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
