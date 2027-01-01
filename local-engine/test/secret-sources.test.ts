/** Secret sources on a real server. The program `op` is a script on this computer that knows one made-up secret. */
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { startTextApi } from "../fake/text-api.ts";
import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { featureFlags, readServiceEnv } from "../src/sidecar.ts";
import { eventually } from "../fake/providers-setup.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const VALUE = "made-up-value-4402";
const TOKEN = "made-up-service-token";
const GOOD = "op://Work/api/key";
// `op` answers only a program whose parent is the T3 server.
const noSignIn = process.platform !== "darwin" && "needs macOS: in Linux T3 starts programs through a launcher process, so op gets no sign-in";
let base: string;
let sidecarBase: string;
let sidecar: Sidecar;
let chat: LocalChat;

before(async () => {
  base = makeBaseDir();
  const options = sidecarOptions(base);
  sidecarBase = options.baseDir;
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
  // An agent's program that writes down its environment, and what `op` says to it.
  writeFileSync(join(bin, "fake-cli"), `#!/bin/sh
env > "${join(base, "cli.env")}"
op --cache=false read --account=my --no-newline ${GOOD} > "${join(base, "cli.op")}" 2>&1
exec "${process.execPath}" "${join(adapterDir, "fake/acp-agent.ts")}"
`);
  chmodSync(join(bin, "fake-cli"), 0o755);
  const accounts = options.initialSettings!["providerInstances"] as Record<string, object>;
  const initialSettings = { ...options.initialSettings, providerInstances: { ...accounts, [FAKE_ACCOUNT]: { ...accounts[FAKE_ACCOUNT], config: { source: "local", commandPath: join(bin, "fake-cli"), commandArgs: [] } } } };
  writeFileSync(join(options.baseDir, "service.env"), `OP_SERVICE_ACCOUNT_TOKEN=${TOKEN}\nANTHROPIC_API_KEY=not-for-the-engine\n`);
  const server = { ...options, env: { ...options.env, PATH: [bin, dirname(process.execPath), "/usr/bin", "/bin"].join(delimiter) } };
  sidecar = await startSidecar({ ...server, initialSettings });
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, server });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

const sources = async () => (await chat.secretSources.list()).sources;

test("a source is added, tested, renamed and removed", { skip: noSignIn }, async () => {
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

test("of two sources with one name at the same time, one is refused", async () => {
  const { secretSources } = chat;
  const both = await Promise.allSettled(["first", "second"].map((account) => secretSources.save({ name: "1Password", account })));
  assert.deepEqual(both.map(({ status }) => status), ["fulfilled", "rejected"]);
  assert.equal((both[1] as PromiseRejectedResult).reason.reason, "taken");
  assert.deepEqual(await sources(), [{ id: "1password", name: "1Password", account: "first", uses: [] }]);
  await secretSources.remove("1password");
});

test("a secret that is pasted as a reference does not come back in the error", async () => {
  await assert.rejects(chat.secretSources.check({ provider: "x", reference: VALUE }), (error: Error & { reason?: string }) => {
    assert.equal(error.reason, "reference");
    return !`${error.message}${String(error.cause)}`.includes(VALUE);
  });
});

test("a text model reads its key from the source, and the source knows it", { skip: noSignIn }, async () => {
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

test("a variable of an account reads its value from the source", { skip: noSignIn }, async () => {
  const { providers, secretSources } = chat;
  await secretSources.save({ name: "Vars", account: "my" });
  const account = { driver: "acpRegistry", enabled: true, config: { source: "local", commandPath: join(base, "bin/fake-cli"), commandArgs: [] } };
  const save = (name: string, reference: string) =>
    providers.save({ ...account, account: name, name, environment: [{ name: "MADE_UP_KEY", value: { provider: "vars", reference }, secret: true }] });
  await save("with_source", GOOD);
  assert.deepEqual((await sources()).find(({ id }) => id === "vars")?.uses.length, 1);
  await chat.threads.create({ id: "vars", folder: base, title: "vars", model: { account: "with_source", model: "default" }, permissionMode: "full-access" });
  const seen = watch(chat, "vars");
  await chat.turns.send("vars", { messageId: crypto.randomUUID(), text: "[[say:done]]" });
  const env = () => (existsSync(join(base, "cli.env")) ? readFileSync(join(base, "cli.env"), "utf8") : "");
  await eventually(() => /^MADE_UP_KEY=/m.test(env()) || undefined, "the variable in the agent's program");
  assert.match(env(), new RegExp(`^MADE_UP_KEY=${VALUE}$`, "m"));
  seen.stop();

  // The engine says which variable it cannot read.
  await save("bad_source", "op://Work/api/missing");
  const bad = await eventually(async () => JSON.stringify(await providers.list()).match(/Could not read [^"]*/)?.[0], "the problem of the account");
  assert.match(bad, /MADE_UP_KEY/);
  await providers.remove("with_source");
  await providers.remove("bad_source");
  await secretSources.remove("vars");
});

test("an agent's request and a pasted secret can name a source", { skip: noSignIn }, async () => {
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

test("op gets the sign-in from the server only; an agent's program and a terminal do not", { skip: noSignIn }, async () => {
  await chat.secretSources.save({ name: "Private", account: "my" });
  assert.deepEqual(await chat.secretSources.check({ provider: "private", reference: GOOD }), { problem: null });

  await chat.threads.create({ id: "leak", folder: base, title: "leak", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
  const seen = watch(chat, "leak");
  await chat.turns.send("leak", { messageId: crypto.randomUUID(), text: "[[say:done]]" });
  await eventually(() => (existsSync(join(base, "cli.op")) && readFileSync(join(base, "cli.op"), "utf8")) || undefined, "the agent's program");
  assert.match(readFileSync(join(base, "cli.env"), "utf8"), /^PATH=/m);
  assert.doesNotMatch(readFileSync(join(base, "cli.env"), "utf8"), new RegExp(`${TOKEN}|OP_SERVICE_ACCOUNT_TOKEN|OP_CONNECT_`));
  assert.equal(readFileSync(join(base, "cli.op"), "utf8"), "no token\n");
  seen.stop();

  let text = "";
  const terminal = await chat.terminal.open({ chatId: "leak", terminalId: "one", columns: 200, rows: 20 }, (output) => {
    if (output.type === "data") text += output.data;
  });
  await eventually(() => (text.includes("$ ") ? true : undefined), "the terminal");
  await terminal.write(`env > ${join(base, "terminal.env")}; op --cache=false read ${GOOD} > ${join(base, "terminal.op")} 2>&1; echo end-$((40+2))\r`);
  await eventually(() => (text.includes("end-42") ? true : undefined), "the commands");
  await terminal.close();
  assert.doesNotMatch(readFileSync(join(base, "terminal.env"), "utf8"), new RegExp(`${TOKEN}|OP_SERVICE_ACCOUNT_TOKEN|OP_CONNECT_`));
  assert.equal(readFileSync(join(base, "terminal.op"), "utf8"), "no token\n");

  const folder = join(sidecarBase, "op-program");
  assert.deepEqual([folder, join(folder, "op")].map((path) => statSync(path).mode & 0o777), [0o700, 0o700]);
  assert.ok(![join(folder, "op"), join(folder, "op.mjs"), sidecar.logPath].some((path) => readFileSync(path, "utf8").includes(TOKEN)));
});

test("Skynet reads a secret as T3 does, for a CLI that it starts itself", async (t) => {
  const printed: string[] = [];
  for (const name of ["log", "info", "warn", "error", "debug"] as const) t.mock.method(console, name, (...args: unknown[]) => printed.push(args.map(String).join(" ")));
  const { secretSources } = chat;
  const reads = () => readFileSync(join(base, "op.log"), "utf8").split("\n").filter((line) => line.endsWith(GOOD)).length;
  await secretSources.save({ name: "Own", account: "acme" });
  const good = { provider: "own", reference: GOOD };
  const bad = { provider: "own", reference: "op://Work/api/missing" };
  const before = existsSync(join(base, "op.log")) ? reads() : 0;
  assert.deepEqual(await secretSources.read([good]), [{ value: VALUE, source: "Own" }]);
  assert.match(readFileSync(join(base, "op.log"), "utf8"), /^--cache=false read --account=acme --no-newline op:\/\/Work\/api\/key$/m);
  // T3 keeps each answer, so a poll does not ask the user to unlock the store again.
  assert.deepEqual(await secretSources.read([good]), [{ value: VALUE, source: "Own" }]);
  assert.equal(reads(), before + 1);
  await secretSources.read([good], { fresh: true });
  assert.equal(reads(), before + 2);
  // A good check is T3's own read, and then the value is read again for the next start.
  await secretSources.check(good);
  const checked = reads();
  await secretSources.read([good]);
  assert.equal(reads(), checked + 1);

  assert.deepEqual(await secretSources.read([good, bad]), [{ value: VALUE, source: "Own" }, { value: null, source: "Own" }]);
  assert.deepEqual(await secretSources.read([{ provider: "gone", reference: GOOD }]), [{ value: null, source: "gone" }]);
  // A pasted secret goes to no program and into no error.
  await assert.rejects(secretSources.read([{ provider: "own", reference: VALUE }]), (error: Error & { reason?: string }) => error.reason === "reference" && !error.message.includes(VALUE));
  // Another account of the source is another secret.
  await secretSources.save({ id: "own", name: "Own", account: "other" });
  await secretSources.read([good]);
  assert.match(readFileSync(join(base, "op.log"), "utf8"), /read --account=other --no-newline op:\/\/Work\/api\/key/);
  await secretSources.remove("own");
  assert.deepEqual(await secretSources.read([good]), [{ value: null, source: "own" }]);

  assert.equal(process.env["OP_SERVICE_ACCOUNT_TOKEN"], undefined);
  assert.ok(![VALUE, TOKEN].some((secret) => printed.join("\n").includes(secret) || readFileSync(sidecar.logPath, "utf8").includes(secret)));
});

test("only the 1Password sign-in and the app id come from the file", () => {
  const folder = makeBaseDir();
  assert.deepEqual(readServiceEnv(folder), { onePassword: {}, githubAppClientId: null });
  writeFileSync(join(folder, "service.env"), "\uFEFFOP_CONNECT_HOST=http://127.0.0.1:1\nPATH=/evil\nT3CODE_FEATURE_FLAGS=\"something, github_app_client_id=Iv1.abc\"\n");
  assert.deepEqual(readServiceEnv(folder), { onePassword: { OP_CONNECT_HOST: "http://127.0.0.1:1" }, githubAppClientId: "Iv1.abc" });
  assert.match(featureFlags("Iv1.abc"), /secret_providers.*github_app_client_id=Iv1\.abc$/);
  assert.ok(!featureFlags(null).includes("github"));
});
