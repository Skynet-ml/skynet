/** A sign-in to a Git host inside the app: a saved token, an own address, the code of an app, and the star. GitHub is a fake. */
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeGitHub } from "../fake/github.ts";
import { openLocalChat, startSidecar, type AppSignInState, type LocalChat, type Sidecar } from "../src/index.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const TOKEN = "made-up-host-token-7719";
const APP_TOKEN = "made-up-app-token-3301";
const CLIENT = "Iv1.madeup";
const PLACE = { kind: "github", host: "github.com" };
let base: string;
let github: Awaited<ReturnType<typeof startFakeGitHub>>;
let sidecar: Sidecar;
let chat: LocalChat;

before(async () => {
  base = makeBaseDir();
  github = await startFakeGitHub(base, sidecarOptions(base));
  mkdirSync(join(github.repositories, "acme"));
  writeFileSync(join(github.options.baseDir, "service.env"), `T3CODE_FEATURE_FLAGS=github_app_client_id=${CLIENT}\n`);
  sidecar = await startSidecar(github.options);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, server: github.options });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  github?.stop();
});

const login = async (kind: string) => (await chat.sourceControl.discover()).hosts.find((host) => host.kind === kind)!.login;
const settled = async (): Promise<AppSignInState> => {
  for (let n = 0; n < 100; n += 1) {
    const state = await chat.sourceControl.appSignInState(PLACE);
    if (state.status !== "waiting") return state;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error("The sign-in did not end.");
};

test("a token is saved for each host, never comes back, and one goes without the other", async () => {
  const { sourceControl } = chat;
  const first = await login("github");
  assert.deepEqual([first?.fields, first?.perHost?.defaultHost, first?.perHost?.newTokenUrl], [[], "github.com", "https://{host}/settings/personal-access-tokens/new"]);
  await sourceControl.saveLogin({ kind: "github", field: "github.com", value: ` ${TOKEN} ` });
  await sourceControl.saveLogin({ kind: "github", field: "Git.Acme.test", value: { provider: "vault", reference: "op://Work/git/token" } });
  const both = await login("github");
  assert.deepEqual(both?.fields.map(({ key, saved, reference }) => [key, saved, reference?.reference ?? null]).sort(), [["git.acme.test", true, "op://Work/git/token"], ["github.com", true, null]]);
  assert.ok(!JSON.stringify(await sourceControl.discover()).includes(TOKEN));
  assert.ok(!readFileSync(join(github.options.baseDir, "userdata", "settings.json"), "utf8").includes(TOKEN));
  await sourceControl.saveLogin({ kind: "github", field: "git.acme.test", value: null });
  assert.deepEqual((await login("github"))?.fields.map(({ key }) => key), ["github.com"]);
  await sourceControl.saveLogin({ kind: "github", field: "github.com", value: null });
  assert.deepEqual((await login("github"))?.fields, []);
});

test("a service with its own address keeps the address and the token", async () => {
  const { sourceControl } = chat;
  await sourceControl.saveLogin({ kind: "bitbucket-data-center", field: "serverUrl", value: "https://git.acme.test/bitbucket" });
  await sourceControl.saveLogin({ kind: "bitbucket-data-center", field: "accessToken", value: TOKEN });
  const saved = await login("bitbucket-data-center");
  assert.equal(saved?.perHost, null);
  assert.deepEqual(saved?.fields.map(({ key, secret, saved: is, text }) => [key, secret, is, text]), [["serverUrl", false, true, "https://git.acme.test/bitbucket"], ["accessToken", true, true, null]]);
  await sourceControl.saveLogin({ kind: "bitbucket-data-center", field: "accessToken", value: null });
  await sourceControl.saveLogin({ kind: "bitbucket-data-center", field: "serverUrl", value: null });
  assert.deepEqual((await login("bitbucket-data-center"))?.fields.map((field) => field.saved), [false, false]);
});

test("a service without a place for a token, and a field that does not exist, are refused", async () => {
  assert.equal(await login("gitlab"), null);
  for (const input of [{ kind: "gitlab", field: "gitlab.com", value: "x" }, { kind: "gitcafe", field: "tokens", value: "x" }, { kind: "github", field: "a b", value: "x" }, { kind: "github", field: "github.com", value: " " }]) {
    await assert.rejects(chat.sourceControl.saveLogin(input), { code: "invalid" });
  }
});

test("the app sign-in gives a code, waits, and then reaches the repositories of the app", async () => {
  const { sourceControl } = chat;
  assert.deepEqual((await login("github"))?.app, { host: "github.com", signedIn: false });
  assert.equal(await sourceControl.appAccess({ ...PLACE, repository: "acme/demo" }), "signed-out");
  assert.deepEqual(await sourceControl.appSignInState(PLACE), { status: "failed", reason: "not-started" });
  const { code, url, expiresAt } = await sourceControl.startAppSignIn(PLACE);
  assert.deepEqual([code, url, expiresAt > Date.now()], ["ABCD-1234", "https://github.com/login/device", true]);
  assert.deepEqual(await sourceControl.appSignInState(PLACE), { status: "waiting" });
  github.signIn.answer = { access_token: APP_TOKEN, token_type: "bearer" };
  assert.deepEqual(await settled(), { status: "done" });
  assert.ok(github.signIn.clients.length > 1 && github.signIn.clients.every((each) => each === CLIENT));
  const found = await sourceControl.discover();
  assert.equal(found.hosts.find((host) => host.kind === "github")?.login?.app?.signedIn, true);
  assert.ok(!JSON.stringify(found).includes(APP_TOKEN));
  assert.equal(await sourceControl.appAccess({ ...PLACE, repository: "acme/demo" }), "covered");
  assert.equal(await sourceControl.appAccess({ ...PLACE, repository: "other/demo" }), "not-covered");
  await sourceControl.appSignOut(PLACE);
  assert.equal((await login("github"))?.app?.signedIn, false);
});

test("a cancelled and a refused app sign-in say why", async () => {
  const { sourceControl } = chat;
  github.signIn.answer = { error: "authorization_pending" };
  await sourceControl.startAppSignIn(PLACE);
  await sourceControl.cancelAppSignIn(PLACE);
  assert.deepEqual(await settled(), { status: "failed", reason: "cancelled" });
  github.signIn.answer = { error: "access_denied" };
  await sourceControl.startAppSignIn(PLACE);
  assert.deepEqual(await settled(), { status: "failed", reason: "denied" });
});

test("the star goes to Skynet's repository only after the call", async () => {
  assert.equal(await chat.sourceControl.starred(), false);
  assert.ok(!github.requests.some((request) => request.startsWith("PUT /user/starred")));
  assert.equal(await chat.sourceControl.star(), true);
  assert.ok(github.requests.includes("PUT /user/starred/Skynet-ml/skynet"));
  assert.equal(await chat.sourceControl.starred(), true);
});
