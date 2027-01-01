/** T3 Connect against a fake relay and a fake sign-in server on this computer. The public address stays off, so no tunnel program starts. */
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { connectConfig, createConnect } from "../src/connect.ts";
import { openLocalChat, type ConnectState } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { WS_METHODS } from "../src/t3.ts";
import { startFakeConnect } from "./fake-connect.ts";
import { makeBaseDir, sidecarOptions, startTestSidecar } from "./harness.ts";

async function until<T>(find: () => T | undefined | false, what: string, ms = 30_000): Promise<T> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const value = find();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(what);
}

const key = (host: string) => `pk_test_${Buffer.from(`${host}$`).toString("base64")}`;
const ENV = { T3CODE_RELAY_URL: "https://relay.invalid", T3CODE_CLERK_PUBLISHABLE_KEY: key("sign-in.invalid"), T3CODE_CLERK_CLI_OAUTH_CLIENT_ID: "client" };

test("the service is set up only with all three values and a safe address", () => {
  assert.deepEqual(connectConfig(ENV), { relayUrl: "https://relay.invalid", signInUrl: "https://sign-in.invalid", clientId: "client", publishableKey: ENV.T3CODE_CLERK_PUBLISHABLE_KEY, tokenTemplate: "t3-relay" });
  assert.equal(connectConfig({ ...ENV, T3CODE_CLERK_JWT_TEMPLATE: "own" })!.tokenTemplate, "own");
  assert.equal(connectConfig({}), undefined);
  for (const name of Object.keys(ENV)) assert.equal(connectConfig({ ...ENV, [name]: " " }), undefined, name);
  assert.equal(connectConfig({ ...ENV, T3CODE_RELAY_URL: "http://relay.invalid" }), undefined);
  assert.equal(connectConfig({ ...ENV, T3CODE_CLERK_PUBLISHABLE_KEY: key("sign-in.invalid/path") }), undefined);
});

test("without the service, the state says so and each action refuses", { timeout: 60_000 }, async () => {
  const { sidecar, baseDir } = await startTestSidecar();
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(baseDir, "state.json") });
  try {
    const states: ConnectState[] = [];
    chat.connect.watch((state) => states.push(state), (error) => assert.fail(error));
    await until(() => states.at(-1), "first state");
    assert.deepEqual(states.at(-1), { configured: false, service: null, signInHost: null, connectConfig: null, signIn: { status: "signed_out" }, emailSignIn: { status: "off" }, link: null, approveDevices: false, waiting: [], trusted: [], computers: null, joining: [] });
    await assert.rejects(chat.connect.signIn(), { code: "unsupported", reason: "not_set_up" });
    await assert.rejects(chat.connect.setAccess({ tunnel: false, publish: true }), { code: "unsupported", reason: "not_set_up" });
    await assert.rejects(chat.connect.sendEmailCode("person@example.invalid"), { code: "unsupported", reason: "not_set_up" });
    await assert.rejects(chat.connect.confirmEmailCode("424242"), { code: "unsupported", reason: "not_set_up" });
    await assert.rejects(chat.connect.connectComputer("env-b", "full-access"), { code: "unsupported", reason: "not_set_up" });
    await assert.rejects(chat.connect.setLiveActivities(true), { reason: "not_linked" });
    await chat.connect.setDeviceApproval(true);
    await until(() => states.at(-1)!.approveDevices, "devices wait for the user");
    // Nothing to end: this is not an error.
    await chat.connect.setAccess({ tunnel: false, publish: false });
    await assert.rejects(chat.connect.approveDevice(""), { code: "invalid" });
    await assert.rejects(chat.connect.approveDevice("nobody"));
    await assert.rejects(chat.connect.revokeDevice("nobody"));
    assert.ok(!existsSync(join(baseDir, "skynet-connect.json")));
  } finally {
    await chat.close();
    await sidecar.stop();
  }
});

test("a person signs in, links this computer, changes the choices, and unlinks", { timeout: 120_000 }, async () => {
  const baseDir = makeBaseDir();
  const fake = await startFakeConnect(baseDir);
  const options = sidecarOptions(baseDir);
  const sidecar = await startSidecar({ ...options, env: { ...options.env, ...fake.env } });
  const file = join(baseDir, "skynet-connect.json");
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(baseDir, "state.json"), connect: connectConfig(fake.env)! });
  try {
    const states: ConnectState[] = [];
    chat.connect.watch((state) => states.push(state), (error) => assert.fail(error));
    const now = () => states.at(-1);
    await until(now, "first state");
    assert.equal(now()!.service, new URL(fake.origin).host);
    assert.deepEqual(now()!.connectConfig, { clerkPublishableKey: fake.env.T3CODE_CLERK_PUBLISHABLE_KEY, clerkJwtTemplate: "t3-relay", relayUrl: fake.origin });
    assert.equal(fake.requests.length, 0, "nothing is sent before the user acts");
    await assert.rejects(chat.connect.setAccess({ tunnel: false, publish: true }), { reason: "signed_out" });
    assert.equal(fake.requests.length, 0);

    // A sign-in that the user stops writes nothing, also when the answer comes later.
    await chat.connect.signIn();
    const { signIn } = await until(() => now()?.signIn.status === "waiting" && now(), "a code");
    assert.deepEqual(signIn, { status: "waiting", code: "ABCD-EFGH", url: `${fake.origin}/device`, expiresAt: (signIn as { expiresAt: string }).expiresAt });
    await chat.connect.cancelSignIn();
    assert.equal(now()!.signIn.status, "signed_out");

    await chat.connect.signIn();
    await until(() => fake.requests.filter(({ path }) => path === "/oauth/token").length > 1, "it asks again while the user decides");
    fake.allow();
    await until(() => now()?.signIn.status === "signed_in", "signed in");
    assert.deepEqual(now()!.signIn, { status: "signed_in", account: "person@example.invalid" });
    assert.equal(statSync(file).mode & 0o777, 0o600);

    await chat.connect.setAccess({ tunnel: false, publish: true });
    const link = now()!.link!;
    assert.equal(link.tunnel, false);
    assert.equal(link.publish, true);
    assert.equal(link.revoked, false);
    assert.equal(link.address, null);
    assert.equal(link.liveActivities, true);
    const made = fake.requests.find(({ path }) => path === "/v1/client/environment-links")!;
    assert.match(made.token!, /^access-/);
    assert.equal(made.body["managedTunnelsEnabled"], false);

    // The same choice does not link again.
    const links = () => fake.paths().filter((path) => path === "POST /v1/client/environment-links").length;
    await chat.connect.setAccess({ tunnel: false, publish: true });
    assert.equal(links(), 1);

    await chat.connect.setLiveActivities(false);
    assert.equal(now()!.link!.liveActivities, false);
    assert.ok(fake.requests.some(({ path, body }) => path.endsWith("/live-activity-preference") && body["liveActivitiesEnabled"] === false));

    // The service keeps its record when it does not answer well, and the user hears it.
    const removed = `DELETE /v1/client/environment-links/${fake.requests.findLast(({ path }) => path.endsWith("/live-activity-preference"))!.path.split("/")[3]}`;
    fake.answers.set(removed, { status: 500, body: {} });
    await assert.rejects(chat.connect.setAccess({ tunnel: false, publish: false }), { reason: "kept_by_service" });
    assert.equal(now()!.link, null);
    fake.answers.clear();

    await chat.connect.setAccess({ tunnel: false, publish: true });
    await chat.connect.setAccess({ tunnel: false, publish: false });
    assert.equal(now()!.link, null);
    assert.ok(fake.paths().includes(removed));

    const seen = JSON.stringify(states);
    for (const secret of ["access-", "refresh-", "device-secret", "environment-secret"]) assert.ok(!seen.includes(secret), secret);
    await chat.connect.signOut();
    assert.equal(now()!.signIn.status, "signed_out");
    assert.ok(!existsSync(file));
  } finally {
    await chat.close();
    await sidecar.stop();
    await fake.close();
  }
});

test("a start without the service removes the stored link, so T3 has nowhere to send to", { timeout: 180_000 }, async () => {
  const baseDir = makeBaseDir();
  const fake = await startFakeConnect(baseDir);
  const options = sidecarOptions(baseDir);
  const secrets = join(baseDir, "userdata", "secrets");
  const stored = () => readdirSync(secrets).filter((name) => name.startsWith("cloud-") && !/^cloud-(link-ed25519|mint-nonce|mint-jti|health-)/.test(name));
  const run = async (env: Record<string, string>, work: (chat: Awaited<ReturnType<typeof openLocalChat>>) => Promise<void>) => {
    const sidecar = await startSidecar({ ...options, env: { ...options.env, ...env } });
    const config = connectConfig(env);
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(baseDir, "state.json"), ...(config ? { connect: config } : {}) });
    try {
      await work(chat);
    } finally {
      await chat.close();
      await sidecar.stop();
    }
  };
  const linkNow = async (chat: Awaited<ReturnType<typeof openLocalChat>>) => {
    const states: ConnectState[] = [];
    const stop = chat.connect.watch((state) => states.push(state), (error) => assert.fail(error));
    const { link } = await until(() => states.at(-1), "state");
    stop();
    return link;
  };
  try {
    await run(fake.env, async (chat) => {
      fake.allow();
      await chat.connect.signIn();
      await until(() => existsSync(join(baseDir, "skynet-connect.json")), "signed in");
      await chat.connect.setAccess({ tunnel: false, publish: true });
    });
    await run(fake.env, async (chat) => assert.ok(await linkNow(chat), "a start with the service keeps the link"));
    assert.ok(stored().length > 3);
    const keys = readdirSync(secrets).filter((name) => name.startsWith("cloud-link-ed25519"));
    // What T3 itself stores for a public address. With these two it starts the tunnel program at each start.
    for (const name of ["cloud-endpoint-runtime-config", "cloud-endpoint-confirmed-origin"]) writeFileSync(join(secrets, `${name}.bin`), "made-up");

    const sent = fake.requests.length;
    // Two of the three values are as good as none.
    const { T3CODE_RELAY_URL: _relay, ...part } = fake.env as Record<string, string>;
    await run(part, async (chat) => assert.equal(await linkNow(chat), null));
    assert.deepEqual(stored(), []);
    assert.deepEqual(readdirSync(secrets).filter((name) => name.startsWith("cloud-link-ed25519")), keys, "the key of this computer stays");
    assert.equal(fake.requests.length, sent);
  } finally {
    await fake.close();
  }
});

/** T3's side as plain data, for paths that a real T3 opens only with a real tunnel. */
function fakeT3(calls: string[], tunnelProgram: "missing" | "unsupported") {
  return {
    http: { baseUrl: "http://127.0.0.1:1", authorization: "x" },
    async call(method: string) {
      calls.push(method);
      return method === WS_METHODS.serverGetConfig ? { environment: { environmentId: "env" } } : { status: tunnelProgram };
    },
    subscribe(method: string, _input: unknown, onItem: (item: unknown) => void) {
      calls.push(method);
      if (method === WS_METHODS.cloudInstallRelayClient) queueMicrotask(() => onItem({ type: "complete", status: { status: "missing" } }));
      return () => {};
    },
  } as never;
}

test("the tunnel program is not downloaded before the user agreed", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({ linked: false, cloudUserId: null, relayUrl: null, relayIssuer: null, publishAgentActivity: false }));
  const calls: string[] = [];
  const missing = createConnect({ connection: fakeT3(calls, "missing") }, connectConfig(ENV));
  await assert.rejects(missing.api.setAccess({ tunnel: true, publish: false }), { reason: "tunnel_program_missing" });
  assert.ok(!calls.includes(WS_METHODS.cloudInstallRelayClient));
  await assert.rejects(missing.api.setAccess({ tunnel: true, publish: false, download: true }), { reason: "tunnel_program_failed" });
  assert.ok(calls.includes(WS_METHODS.cloudInstallRelayClient));
  await assert.rejects(createConnect({ connection: fakeT3([], "unsupported") }, connectConfig(ENV)).api.setAccess({ tunnel: true, publish: false, download: true }), { reason: "tunnel_program_unsupported" });
});

test("an old sign-in renews itself, and an ended one signs out", { timeout: 60_000 }, async () => {
  const baseDir = makeBaseDir();
  const fake = await startFakeConnect(baseDir);
  const file = join(baseDir, "skynet-connect.json");
  const { sidecar } = await startTestSidecar(baseDir);
  writeFileSync(file, JSON.stringify({ token: { access: "old", refresh: "old-refresh", expiresAt: Date.now() - 1, account: "a" } }));
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(baseDir, "state.json"), connect: connectConfig(fake.env)! });
  const link = () => chat.connect.setAccess({ tunnel: false, publish: true });
  try {
    fake.answers.set("POST /v1/client/environment-link-challenges", { status: 403, body: { code: "environment_link_limit_exceeded", maxTunnels: 1 } });
    // Each new key is old at once, so the next call renews it again.
    fake.answers.set("POST /oauth/token", () => fake.token(1));
    await assert.rejects(link(), { reason: "tunnel_limit" });
    assert.equal(fake.requests[0]!.body["refresh_token"], "old-refresh");
    assert.equal(fake.requests[1]!.token, "access-1");
    assert.equal(JSON.parse(readFileSync(file, "utf8")).token.refresh, "refresh-1");

    fake.answers.set("POST /oauth/token", { status: 503, body: {} });
    await assert.rejects(link(), { reason: "service" });
    assert.ok(existsSync(file), "a short failure keeps the sign-in");
    fake.answers.set("POST /oauth/token", { status: 400, body: { error: "invalid_grant" } });
    await assert.rejects(link(), { reason: "signed_out" });
    assert.ok(!existsSync(file));
  } finally {
    await chat.close();
    await sidecar.stop();
    await fake.close();
  }
});

test("a device waits for the user, and an approved one is listed until it is removed", async (t) => {
  const posts: unknown[] = [];
  t.mock.method(globalThis, "fetch", async (input: string | URL, init: RequestInit) => {
    const url = String(input);
    if (init.method === "GET") return Response.json({ linked: false, cloudUserId: null, relayUrl: null, relayIssuer: null, publishAgentActivity: false });
    posts.push([new URL(url).pathname, JSON.parse(String(init.body))]);
    return Response.json(url.endsWith("/approve") ? { approved: true } : { revoked: false });
  });
  const device = { verificationCode: "123 456", client: { label: "Tablet", os: "iOS" } };
  const connection = {
    http: { baseUrl: "http://127.0.0.1:1", authorization: "x" },
    subscribe(method: string, _input: unknown, onItem: (item: unknown) => void) {
      if (method === WS_METHODS.subscribeServerConfig) {
        queueMicrotask(() => onItem({ type: "snapshot", config: { settings: { requireConnectDeviceApproval: true } } }));
        return () => {};
      }
      const approved = posts.length > 0;
      queueMicrotask(() => {
        onItem({ type: "snapshot", payload: { clientSessions: [], pairingLinks: approved ? [] : [{ id: "plain" }], ...(approved ? { connectDevices: [{ proofKeyThumbprint: "thumb", ...device, approvedAt: "2027-01-01T00:00:00.000Z" }] } : {}) } });
        if (!approved) onItem({ type: "pairingLinkUpserted", payload: { id: "wait", connectDeviceRequest: device } });
      });
      return () => {};
    },
  } as never;
  const { api } = createConnect({ connection }, connectConfig(ENV));
  const states: ConnectState[] = [];
  const stop = api.watch((state) => states.push(state), (error) => assert.fail(error));
  const { waiting } = await until(() => states.findLast((state) => state.waiting.length > 0), "waiting device");
  assert.deepEqual(waiting, [{ id: "wait", code: "123 456", label: "Tablet", os: "iOS" }]);
  await api.approveDevice("wait");
  const { trusted, waiting: left } = await until(() => states.findLast((state) => state.trusted.length > 0), "trusted device");
  assert.deepEqual(left, []);
  assert.deepEqual(trusted.map(({ id, code, label }) => ({ id, code, label })), [{ id: "thumb", code: "123 456", label: "Tablet" }]);
  await assert.rejects(api.revokeDevice("thumb"), { code: "not_found" });
  assert.deepEqual(posts, [["/api/auth/connect-devices/approve", { pairingLinkId: "wait" }], ["/api/auth/connect-devices/revoke", { proofKeyThumbprint: "thumb" }]]);
  stop();
});
