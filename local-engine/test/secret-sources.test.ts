/** Secret sources on a real server. The program `op` is a script on this computer that knows one made-up secret. */
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { startTextApi } from "../fake/text-api.ts";
import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { featureFlags, readServiceEnv } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const VALUE = "made-up-value-4402";
const TOKEN = "made-up-service-token";
const GOOD = "op://Work/api/key";
let base: string;
let sidecar: Sidecar;
let chat: LocalChat;

before(async () => {
  base = makeBaseDir();
  const options = sidecarOptions(base);
  const bin = join(base, "bin");
  mkdirSync(bin, { recursive: true });
  // Like the real program, it works only when the token is in its environment.
  writeFileSync(join(bin, "op"), `#!/bin/sh
echo "$@" >> "${join(base, "op.log")}"
[ "$OP_SERVICE_ACCOUNT_TOKEN" = "${TOKEN}" ] || { echo "no token" >&2; exit 1; }
for last; do :; done
[ "$last" = "${GOOD}" ] || exit 1
printf %s "${VALUE}"
`);
  chmodSync(join(bin, "op"), 0o755);
  writeFileSync(join(options.baseDir, "service.env"), `OP_SERVICE_ACCOUNT_TOKEN=${TOKEN}\nANTHROPIC_API_KEY=not-for-the-engine\n`);
  sidecar = await startSidecar({ ...options, env: { ...options.env, PATH: [bin, dirname(process.execPath), "/usr/bin", "/bin"].join(delimiter) } });
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, server: options });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const sources = async () => (await chat.secretSources.list()).sources;

test("a source is added, tested, renamed and removed", async () => {
  const { secretSources } = chat;
  const empty = await secretSources.list();
  assert.deepEqual([empty.sources, empty.signIn], [[], "service-account"]);
  assert.match(empty.environmentFile ?? "", /service\.env$/);
  assert.ok(!JSON.stringify(empty).includes(TOKEN));

  await secretSources.save({ name: " Work Vault ", account: "acme.1password.com" });
  assert.deepEqual(await sources(), [{ id: "work-vault", name: "Work Vault", account: "acme.1password.com", uses: [] }]);
  await assert.rejects(secretSources.save({ name: "work vault", account: "acme.1password.com" }), { code: "invalid", reason: "taken" });
  await assert.rejects(secretSources.save({ name: "Other", account: "--account=x" }), { code: "invalid", reason: "account" });
  await assert.rejects(secretSources.save({ name: " ", account: "a" }), { code: "invalid", reason: "name" });
  await assert.rejects(secretSources.save({ id: "nothing", name: "a", account: "a" }), { code: "not_found" });

  assert.deepEqual(await secretSources.check({ provider: "work-vault", reference: GOOD }), { problem: null });
  assert.match(readFileSync(join(base, "op.log"), "utf8"), /read --account=acme\.1password\.com/);
  const { problem } = await secretSources.check({ provider: "work-vault", reference: "op://Work/api/missing" });
  assert.ok(problem && !problem.includes(VALUE));

  await secretSources.save({ id: "work-vault", name: "Team", account: "my" });
  assert.deepEqual(await sources(), [{ id: "work-vault", name: "Team", account: "my", uses: [] }]);
  await secretSources.remove("work-vault");
  assert.deepEqual(await sources(), []);
  await assert.rejects(secretSources.remove("work-vault"), { code: "not_found" });
});

test("a secret that is pasted as a reference does not come back in the error", async () => {
  await assert.rejects(chat.secretSources.check({ provider: "x", reference: VALUE }), (error: Error & { reason?: string }) => {
    assert.equal(error.reason, "reference");
    return !`${error.message}${String(error.cause)}`.includes(VALUE);
  });
});

test("a text model reads its key from the source, and the source knows it", async () => {
  const api = await startTextApi(VALUE);
  try {
    await chat.secretSources.save({ name: "Keys", account: "my" });
    const [saved] = await chat.textGeneration.saveGenerator({ name: "My API", kind: "openaiCompatible", url: api.url, key: { provider: "keys", reference: GOOD } });
    assert.equal(saved?.hasKey, true);
    assert.ok((saved?.models.length ?? 0) > 0);
    assert.deepEqual((await sources())[0]?.uses.map(({ area, owner }) => [area, owner]), [["textModel", "My API"]]);
    await chat.secretSources.remove("keys");
    assert.equal((await chat.textGeneration.generators())[0]?.hasKey, false);
  } finally {
    await api.stop();
  }
});

test("an agent's request and a pasted secret can name a source", async () => {
  await chat.secretSources.save({ name: "Agent", account: "my" });
  await chat.threads.create({ id: "asks", folder: base, title: "asks", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
  const seen = watch(chat, "asks");
  const input = Buffer.from(JSON.stringify({ label: "Deploy key", reason: "To deploy." })).toString("base64");
  await chat.turns.send("asks", { messageId: crypto.randomUUID(), text: `[[t3:request_secret ${input}]][[say:done]]` });
  const asked = await seen.frame("agent_request");
  await assert.rejects(chat.requests.saveReference("asks", asked.id, { provider: "agent", reference: "op://Work/api/missing" }), { reason: "reference_unreadable" });
  assert.equal((await chat.requests.saveReference("asks", asked.id, { provider: "agent", reference: GOOD })).status, "saved");
  const { file } = await chat.requests.storeReference("asks", { provider: "agent", reference: GOOD });
  assert.equal(readFileSync(file, "utf8").trim(), VALUE);
  seen.stop();
});

test("only the 1Password sign-in and the app id come from the file", () => {
  const folder = makeBaseDir();
  assert.deepEqual(readServiceEnv(folder), { onePassword: {}, githubAppClientId: null });
  writeFileSync(join(folder, "service.env"), "\uFEFFOP_CONNECT_HOST=http://127.0.0.1:1\nPATH=/evil\nT3CODE_FEATURE_FLAGS=\"something, github_app_client_id=Iv1.abc\"\n");
  assert.deepEqual(readServiceEnv(folder), { onePassword: { OP_CONNECT_HOST: "http://127.0.0.1:1" }, githubAppClientId: "Iv1.abc" });
  assert.match(featureFlags("Iv1.abc"), /secret_providers.*github_app_client_id=Iv1\.abc$/);
  assert.ok(!featureFlags(null).includes("github"));
});
