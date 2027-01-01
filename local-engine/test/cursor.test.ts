import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { eventually, startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import { openLocalChat, type SignInStep } from "../src/index.ts";
import { hasCursorSdk } from "../src/providers.ts";
import { adapterDir, watch } from "./harness.ts";

const KEY = "made-up-cursor-key";
let cursor: Server;
let fake: FakeAccounts;
/** The key of each request that T3 sent to the fake Cursor. */
const keys: string[] = [];

before(async () => {
  cursor = createServer((request, response) => {
    const key = (request.headers.authorization ?? "").replace("Bearer ", "");
    keys.push(key);
    const known = [KEY, "made-up-browser-key"].includes(key);
    const body = !known
      ? { error: { code: "unauthorized", message: "no" } }
      : request.url === "/v1/me"
        ? { apiKeyName: "Test", createdAt: "2026-01-01T00:00:00Z", userEmail: "one@example.invalid" }
        : request.url === "/v1/models"
          ? { items: [{ id: "composer-test", displayName: "Composer Test" }] }
          : {};
    response.writeHead(known ? 200 : 401, { "content-type": "application/json" }).end(JSON.stringify(body));
  });
  await new Promise<void>((resolve) => cursor.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${(cursor.address() as AddressInfo).port}`;
  fake = await startFakeAccounts({
    CURSOR_BACKEND_URL: url, CURSOR_API_ENDPOINT: url, CURSOR_API_KEY: "", NODE_OPTIONS: `--require ${join(adapterDir, "fake/cursor-sdk.cjs")}`,
  });
});
after(async () => {
  await fake?.stop();
  cursor?.close();
});

const account = async () => (await fake.chat.providers.list()).find((entry) => entry.account === "cursor")!;
const checked = (signIn: string) =>
  eventually(async () => {
    const found = await account();
    return found.signIn === signIn ? found : undefined;
  }, `cursor ${signIn}`).catch(async (error) => assert.fail(`${error.message}: ${JSON.stringify(await account())}`));

test("an API key signs Cursor in, brings its models, starts a chat, and goes away with a sign-out", async () => {
  const { providers } = fake.chat;
  await assert.rejects(providers.setApiKey("cursor", "two words"), { code: "invalid" });
  await assert.rejects(providers.setApiKey("codex", KEY), { code: "unsupported" });
  await assert.rejects(providers.setApiKey("nobody", KEY), { code: "not_found" });
  await providers.save({ account: "cursor", driver: "cursor", enabled: false, environment: [{ name: "OTHER", value: "kept", secret: false }] });

  await providers.setApiKey("cursor", ` ${KEY}\n`);
  const signedIn = await checked("signed_in");
  assert.deepEqual([signedIn.enabled, signedIn.email, signedIn.canSignOut, signedIn.cursor], [true, "one@example.invalid", true, { sdkMissing: false, usesKey: true, usageAllowed: false }]);
  assert.ok(keys.includes(KEY));
  assert.ok(!JSON.stringify(signedIn).includes(KEY));
  await assert.rejects(providers.signIn("cursor", () => {}), { code: "refused" });

  const models = await eventually(async () => {
    const found = await fake.chat.models.list("cursor");
    return found.length ? found : undefined;
  }, "models");
  assert.deepEqual(models.map(({ id, name }) => [id, name]), [["composer-test", "Composer Test"]]);

  await providers.setUsageAccess("cursor", "allowed");
  assert.equal((await account()).cursor?.usageAllowed, true);
  await providers.setUsageAccess("cursor", "denied");
  assert.equal((await account()).cursor?.usageAllowed, false);

  const id = "cursor-chat";
  await fake.chat.threads.create({ id, folder: fake.project, title: "Chat", model: { account: "cursor", model: "composer-test" }, permissionMode: "full-access" });
  const watched = watch(fake.chat, id);
  await fake.chat.turns.send(id, { messageId: "first", text: "knock" });
  await eventually(() => (JSON.stringify(watched.updates).includes("Cursor heard: knock") ? true : undefined), "an answer").catch((error) => assert.fail(`${error.message}: ${JSON.stringify(watched.updates).slice(-1500)}`));
  watched.stop();

  await providers.signOut("cursor");
  const out = await checked("signed_out");
  assert.deepEqual([out.canSignOut, out.cursor?.usesKey], [false, false]);
});

test("a wrong key says that Cursor refused it", async () => {
  await fake.chat.providers.setApiKey("cursor", "made-up-wrong-key");
  await eventually(() => (keys.includes("made-up-wrong-key") ? true : undefined), "a question to Cursor");
  const refused = await eventually(async () => {
    const found = await account();
    return found.cursor?.usesKey && found.signIn === "signed_out" ? found : undefined;
  }, "a refused key");
  assert.equal(refused.canSignOut, true);
  assert.ok(!JSON.stringify(refused).includes("made-up-wrong-key"));
  await fake.chat.providers.signOut("cursor");
});

test("the browser sign-in gives Cursor's address one time, and a sign-out forgets it", async () => {
  await eventually(async () => ((await account()).cursor?.usesKey === false ? true : undefined), "no key");
  const steps: SignInStep[] = [];
  await fake.chat.providers.signIn("cursor", (step) => steps.push(step));
  await eventually(() => steps.find((step) => step.type === "done" || step.type === "failed"), "end");
  assert.deepEqual(steps, [{ type: "browser", url: "https://cursor.example.invalid/login" }, { type: "done" }]);
  assert.equal((await checked("signed_in")).cursor?.usesKey, false);
  await fake.chat.providers.signOut("cursor");
  await checked("signed_out");
});

test("without the SDK the app says so, and the browser sign-in does not start", async () => {
  const folder = mkdtempSync(join(tmpdir(), "no-sdk-"));
  const entry = join(folder, "bin.mjs");
  writeFileSync(entry, "");
  assert.equal(hasCursorSdk(entry), false);
  const { httpBaseUrl } = fake.sidecar;
  const chat = await openLocalChat({ httpBaseUrl, credential: fake.sidecar.bootstrapToken, server: { entry, baseDir: fake.baseDir, nodePath: process.execPath, env: {} } });
  try {
    const found = (await chat.providers.list()).find((one) => one.account === "cursor");
    assert.equal(found?.cursor?.sdkMissing, true);
    await assert.rejects(chat.providers.signIn("cursor", () => {}), { code: "unsupported", message: /Cursor SDK is not part of this app/ });
  } finally {
    await chat.close();
  }
});
