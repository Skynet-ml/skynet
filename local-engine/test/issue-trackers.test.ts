/** The account of Linear and the folders that it serves, against a fake Linear. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { LINEAR_KEYS, startFakeLinear } from "../fake/linear.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let linear: Awaited<ReturnType<typeof startFakeLinear>>;
let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;

before(async () => {
  const base = makeBaseDir();
  linear = await startFakeLinear();
  const options = sidecarOptions(base);
  sidecar = await startSidecar({ ...options, env: { ...options.env, T3CODE_LINEAR_API_URL: linear.url } });
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  folder = join(base, "app");
  mkdirSync(folder);
  await chat.threads.create({ id: "app", folder, title: "App", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  linear?.stop();
});

const read = async () => {
  const { accounts, folders } = await chat.issueTrackers.list();
  return { accounts: accounts.filter((account) => account.tracker === "linear"), app: folders.find((entry) => entry.path === folder)! };
};

test("a key that works connects Linear, folders take scopes in a stable order, and disconnect frees them", async () => {
  const start = await read();
  assert.deepEqual(start.accounts.map(({ accountId, name, connected, person, scopes }) => [accountId, name, connected, person, scopes]), [[null, "Linear", false, null, []]]);
  assert.equal(start.app.bound, null);

  const wrong = await chat.issueTrackers.connect({ tracker: "linear", key: "a-wrong-key" }).catch((error: unknown) => error as Error & { reason?: string });
  assert.equal(wrong?.reason, "rejected");
  assert.ok(!JSON.stringify([wrong?.message, wrong?.cause]).includes("a-wrong-key"));
  assert.equal((await read()).accounts[0]!.connected, false);

  await chat.issueTrackers.connect({ tracker: "linear", key: LINEAR_KEYS.ada });
  const list = await chat.issueTrackers.list();
  assert.ok(!JSON.stringify(list).includes(LINEAR_KEYS.ada), "the key never comes back");
  const { accounts, app } = await read();
  assert.deepEqual([accounts[0]!.connected, accounts[0]!.person, accounts[0]!.scopes], [true, "ada", [{ key: "APP", name: "App" }, { key: "WEB", name: "Web" }]]);

  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", scopes: ["WEB"] });
  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", scopes: ["APP", "WEB"] });
  assert.deepEqual((await read()).app.bound, { tracker: "linear", accountId: null, scopes: ["WEB", "APP"] });
  const { places } = await chat.issues.list({ scope: "everyone", state: "open", sort: "updated", refresh: true });
  assert.deepEqual(places.map((place) => place.name).sort(), ["APP", "WEB"], "the issues page reads the bound teams");

  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", scopes: [] });
  assert.equal((await read()).app.bound, null);
  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", scopes: ["APP"] });
  await chat.issueTrackers.disconnect({ tracker: "linear" });
  const end = await read();
  assert.deepEqual([end.accounts[0]!.connected, end.app.bound], [false, null]);
});

test("a second account has its own folders, and the same key is refused twice", async () => {
  await chat.issueTrackers.connect({ tracker: "linear", key: LINEAR_KEYS.ada });
  await assert.rejects(chat.issueTrackers.connect({ tracker: "linear", add: true, key: LINEAR_KEYS.ada }), { reason: "duplicate" });
  await chat.issueTrackers.connect({ tracker: "linear", add: true, key: LINEAR_KEYS.ben });
  const { accounts, app } = await read();
  assert.deepEqual(accounts.map(({ person }) => person), ["ada", "ben"]);
  const accountId = accounts[1]!.accountId!;
  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", accountId, scopes: ["WEB"] });
  assert.deepEqual((await read()).app.bound, { tracker: "linear", accountId, scopes: ["WEB"] });
  await chat.issueTrackers.bind({ folder: app.id, tracker: "linear", accountId, scopes: [] });
  assert.equal((await read()).app.bound, null);
  await chat.issueTrackers.disconnect({ tracker: "linear", accountId });
  assert.equal((await read()).accounts.length, 1);
});
