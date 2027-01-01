import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { eventually, startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import type { SignInStep } from "../src/index.ts";
import { toAccount } from "../src/providers.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, watch } from "./harness.ts";

/** T3's own download of Codex, as it lies there when T3 starts. */
const OWN_CODEX = "tools/codex/0.159.0";
let fake: FakeAccounts;
before(async () => void (fake = await startFakeAccounts({}, (baseDir) => void mkdirSync(join(baseDir, OWN_CODEX), { recursive: true }))));
after(() => fake?.stop());

const account = async (name: string) => (await fake.chat.providers.list()).find((entry) => entry.account === name);
const state = (folder: string) => JSON.parse(readFileSync(join(folder, "state.json"), "utf8"));
const codex = (name: string, folder: string, more: object = {}) =>
  fake.chat.providers.save({ account: name, driver: "codex", enabled: true, config: { binaryPath: fake.cli, homePath: folder }, ...more });
const checked = (name: string, signIn: string) =>
  eventually(async () => {
    const found = await account(name);
    return found?.signIn === signIn ? found : undefined;
  }, `${name} ${signIn}`);

async function signIn(name: string) {
  const steps: SignInStep[] = [];
  const session = await fake.chat.providers.signIn(name, (step) => steps.push(step));
  const text = () => steps.map((step) => (step.type === "terminal" ? step.output : "")).join("");
  return {
    steps, session, text,
    has: (part: string) => eventually(() => (text().includes(part) ? true : undefined), `${part} in ${JSON.stringify(steps)}`),
    end: () => eventually(() => steps.find((step) => step.type !== "terminal"), `end of ${JSON.stringify(steps)}`),
  };
}

test("the list has every CLI, with installed state and version", async () => {
  const accounts = await fake.chat.providers.list();
  const drivers = new Set(accounts.map((entry) => entry.driver));
  for (const driver of ["codex", "claudeAgent", "githubCopilot", "cursor", "antigravity", "opencode", "fx", "kiro", "muse", "pi", "acpRegistry"]) {
    assert.ok(drivers.has(driver), `${driver} in ${[...drivers]}`);
  }
  await eventually(async () => ((await account(FAKE_ACCOUNT))?.installed ? true : undefined), "installed agent");
});

test("one CLI has several accounts: add, rename, turn off and on, remove", async () => {
  const lists: string[][] = [];
  const stop = fake.chat.providers.watch((accounts) => lists.push(accounts.map((entry) => entry.name)), (error) => assert.fail(error));
  await codex("codex_1", fake.folder("1", { email: "one@example.invalid" }), { name: "One", environment: [{ name: "SECRET", value: "s", secret: true }] });
  await codex("codex_2", fake.folder("2", { email: "two@example.invalid" }), { name: "Two" });
  assert.deepEqual([(await checked("codex_1", "signed_in")).email, (await checked("codex_2", "signed_in")).email], ["one@example.invalid", "two@example.invalid"]);
  const one = (await account("codex_1"))!;
  assert.deepEqual([one.driver, one.name, one.installed, one.version], ["codex", "One", true, "0.159.0"]);

  await fake.chat.providers.save({ account: "codex_1", driver: "codex", name: "Renamed", enabled: true });
  assert.equal((await eventually(async () => ((await account("codex_1"))?.name === "Renamed" ? account("codex_1") : undefined), "new name"))!.name, "Renamed");
  assert.equal((await checked("codex_1", "signed_in")).email, "one@example.invalid");
  await fake.chat.providers.save({ account: "codex_1", driver: "codex", enabled: false });
  const off = await eventually(async () => ((await account("codex_1"))?.enabled === false ? account("codex_1") : undefined), "account off");
  assert.equal(off!.name, "Renamed");
  await fake.chat.providers.save({ account: "codex_1", driver: "codex", enabled: true });
  assert.equal((await checked("codex_1", "signed_in")).email, "one@example.invalid");
  await assert.rejects(fake.chat.providers.save({ account: "codex_1", driver: "claudeAgent", enabled: true }), { code: "invalid" });

  await fake.chat.providers.remove("codex_2");
  await eventually(async () => ((await account("codex_2")) === undefined ? true : undefined), "removed account");
  await assert.rejects(fake.chat.providers.remove("codex_2"), { code: "not_found" });
  await eventually(() => (lists.some((names) => names.includes("Two")) && lists.at(-1)!.includes("Renamed") && !lists.at(-1)!.includes("Two") ? true : undefined), "watched changes");
  stop();
});

test("refresh reads the CLI again", async () => {
  const folder = fake.folder("refresh", {});
  await codex("codex_refresh", folder);
  await checked("codex_refresh", "signed_out");
  fake.folder("refresh", { email: "later@example.invalid" });
  await fake.chat.providers.refresh("codex_refresh");
  assert.equal((await account("codex_refresh"))!.email, "later@example.invalid");
});

test("sign-in is the CLI's own terminal, for its own account; sign-out ends it", async () => {
  const folder = fake.folder("login", {});
  await codex("codex_login", folder);
  await checked("codex_login", "signed_out");
  const good = await signIn("codex_login");
  await good.has("Code: ");
  await good.session.reply({ terminal: "good\r" });
  assert.deepEqual(await good.end(), { type: "done" });
  assert.deepEqual(state(folder).args, ["login"]);
  assert.equal((await account("codex_login"))!.email, "new@example.invalid");
  await fake.chat.providers.signOut("codex_login");
  await checked("codex_login", "signed_out");
  assert.equal(state(folder).email, undefined);
});

test("a wrong code and a cancel end the sign-in as failed", async () => {
  const wrong = await signIn("codex_login");
  await wrong.has("Code: ");
  await wrong.session.reply({ terminal: "bad\r" });
  assert.deepEqual(await wrong.end(), { type: "failed", message: "The command ended with code 3." });
  const left = await signIn("codex_login");
  await left.has("Code: ");
  await left.session.cancel();
  assert.deepEqual(await left.end(), { type: "failed", message: "Cancelled." });
  await assert.rejects(left.session.reply({}), { code: "invalid" });
});

const env = (folder: string, more: Record<string, string> = {}) =>
  Object.entries({ FAKE_CLI_HOME: folder, ...more }).map(([name, value]) => ({ name, value, secret: false }));

for (const [driver, args, enter] of [
  ["claudeAgent", ["auth", "login"], false],
  ["githubCopilot", ["login"], false],
  ["opencode", ["auth", "login"], false],
  ["kiro", ["login", "--use-device-flow"], false],
  ["fx", ["login"], true],
  ["muse", ["login"], true],
  ["pi", [], true],
] as const) {
  test(`${driver}: its own login command runs in the terminal${enter ? ", and the browser opens once" : ""}`, async () => {
    const name = `${driver}_t`;
    const folder = fake.folder(name, {});
    await fake.chat.providers.save({ account: name, driver, enabled: true, environment: env(folder, enter ? { FAKE_ENTER: "1" } : {}), config: { binaryPath: fake.cli } });
    await eventually(() => account(name), name);
    const login = await signIn(name);
    await login.has("Code: ");
    assert.deepEqual(state(folder).args, args);
    if (enter) assert.equal(readFileSync(join(folder, "browser.log"), "utf8"), "opened\n");
    await login.session.reply({ terminal: "good\r" });
    const end = await login.end();
    // The fake answers only Codex's status protocol, so T3 may still call another CLI signed out.
    assert.ok(end.type === "done" || (end.type === "failed" && end.message === "The CLI is still signed out."), JSON.stringify(end));
    assert.equal(state(folder).email, "new@example.invalid");
    if (["kiro", "fx", "muse"].includes(driver)) {
      await fake.chat.providers.signOut(name);
      assert.deepEqual(state(folder), {});
    }
    if (["opencode", "pi"].includes(driver)) await assert.rejects(fake.chat.providers.signOut(name), { code: "unsupported" });
  });
}

test("a failed sign-out command is an error", async () => {
  const folder = fake.folder("kiro_bad", {});
  await fake.chat.providers.save({ account: "kiro_bad", driver: "kiro", enabled: true, environment: env(folder, { FAKE_LOGOUT_CODE: "9" }), config: { binaryPath: fake.cli } });
  await eventually(() => account("kiro_bad"), "kiro_bad");
  await assert.rejects(fake.chat.providers.signOut("kiro_bad"), { code: "refused", message: /code 9/ });
});

test("antigravity signs in to the private profile that T3 reads", async () => {
  const folder = fake.folder("agy", {});
  await fake.chat.providers.save({ account: "agy_t", driver: "antigravity", enabled: true, environment: env(folder), config: { binaryPath: fake.cli } });
  await eventually(() => account("agy_t"), "agy_t");
  const login = await signIn("agy_t");
  await login.has("Code: ");
  const { args, env: seen } = state(folder);
  assert.deepEqual([args[0], args[1], ...args.slice(3)], ["acp", "--gemini-dir", "--app-data-dir", "antigravity-acp", "--login"]);
  assert.match(args[2], /\/providers\/antigravity\/[0-9a-f]{64}$/);
  assert.ok(args[2].startsWith(fake.baseDir));
  assert.equal(seen.GEMINI_HOME, args[2]);
  assert.ok(seen.SSH_CONNECTION);
  await login.session.cancel();
});

test("an unknown account has no sign-in", async () => {
  await assert.rejects(fake.chat.providers.signIn("nobody", () => {}), { code: "not_found" });
});

const agent = (name: string, environment: Record<string, string>) =>
  fake.chat.providers.save({
    account: name, driver: "acpRegistry", enabled: true,
    environment: Object.entries(environment).map(([key, value]) => ({ name: key, value, secret: false })),
    config: { source: "local", commandPath: process.execPath, commandArgs: [join(adapterDir, "fake/providers-acp-agent.ts")] },
  });

test("an ACP agent signs in with its terminal method, never its browser one, and signs out", async () => {
  const file = join(fake.baseDir, "acp-state");
  await agent("acp_login", { FAKE_ACP_STATE: file });
  await eventually(async () => ((await account("acp_login"))?.installed ? true : undefined), "agent");
  const wrong = await signIn("acp_login");
  await wrong.has("Code: ");
  await wrong.session.reply({ terminal: "bad\r" });
  assert.equal((await wrong.end()).type, "failed");
  const good = await signIn("acp_login");
  await good.has("Code: ");
  await good.session.reply({ terminal: "good\r" });
  assert.deepEqual(await good.end(), { type: "done" });
  assert.equal(good.text().split("Code: ").length, 2);
  assert.ok(existsSync(file));
  await checked("acp_login", "signed_in");
  await fake.chat.providers.signOut("acp_login");
  assert.ok(!existsSync(file));
});

test("an ACP agent without a terminal method signs in at an address, only after the user agrees", async () => {
  const file = join(fake.baseDir, "acp-browser-state");
  await agent("acp_browser", { FAKE_ACP_STATE: file, FAKE_ACP_BROWSER: "1" });
  await eventually(async () => ((await account("acp_browser"))?.installed ? true : undefined), "agent");
  const page = (steps: SignInStep[]) => eventually(() => steps.find((step) => step.type === "browser"), "address");
  const over = (steps: SignInStep[]) => eventually(() => steps.find((step) => step.type === "done" || step.type === "failed"), "end");
  const no = await signIn("acp_browser");
  assert.deepEqual(await page(no.steps), { type: "browser", url: "https://example.invalid/login" });
  await assert.rejects(no.session.reply({ terminal: "x" }), { code: "refused" });
  assert.ok(!existsSync(file));
  await no.session.reply({ confirm: false });
  assert.equal((await over(no.steps)).type, "failed");
  assert.ok(!existsSync(file));
  const yes = await signIn("acp_browser");
  await page(yes.steps);
  await yes.session.reply({ confirm: true });
  assert.deepEqual(await over(yes.steps), { type: "done" });
  await checked("acp_browser", "signed_in");
});

test("an ACP agent without a sign-in method is refused", async () => {
  await agent("acp_none", { FAKE_ACP_STATE: join(fake.baseDir, "none"), FAKE_ACP_NO_LOGIN: "1" });
  await eventually(async () => ((await account("acp_none"))?.installed ? true : undefined), "agent");
  await assert.rejects(fake.chat.providers.signIn("acp_none", () => {}), { code: "unsupported" });
});

test("an account says whether the engine can sign it out", async () => {
  const file = join(fake.baseDir, "acp-own-state");
  writeFileSync(file, "in");
  // Without a sign-in method T3 runs no sign-in for this agent, so only the agent's own `logout` ends its login.
  await agent("acp_own", { FAKE_ACP_STATE: file, FAKE_ACP_NO_LOGIN: "1" });
  await eventually(async () => ((await account("acp_own"))?.canSignOut ? true : undefined), "agent with a sign-out");
  await fake.chat.providers.signOut("acp_own");
  assert.ok(!existsSync(file));

  await agent("acp_no_logout", { FAKE_ACP_STATE: file, FAKE_ACP_NO_LOGIN: "1", FAKE_ACP_NO_LOGOUT: "1" });
  await eventually(async () => ((await account("acp_no_logout"))?.status === "ready" ? true : undefined), "agent without a sign-out");
  assert.equal((await account("acp_no_logout"))!.canSignOut, false);
  await assert.rejects(fake.chat.providers.signOut("acp_no_logout"), { code: "unsupported" });
  await assert.rejects(fake.chat.providers.startUpdate("acp_no_logout"), { code: "unsupported" });

  const can = Object.fromEntries((await fake.chat.providers.list()).map((entry) => [entry.driver, entry.canSignOut]));
  assert.deepEqual([can.cursor, can.pi, can.opencode, can.codex, can.kiro], [false, false, false, true, true]);

  const reads = Object.fromEntries((await fake.chat.providers.list()).map((entry) => [entry.driver, entry.readsFolder]));
  assert.deepEqual([reads.claudeAgent, reads.codex, reads.cursor, reads.acpRegistry], [true, true, false, false]);

  assert.ok((await fake.chat.providers.list()).every((entry) => entry.rollsBack), "T3 reads a CLI that says nothing as one that can go back");
});

test("an account says when its CLI cannot go back to an earlier message", () => {
  const provider = { instanceId: "one", driver: "codex", enabled: true, installed: true, version: null, status: "ready", auth: { status: "unknown" }, models: [], slashCommands: [], skills: [] };
  const rollsBack = (supportsConversationRollback?: boolean) => toAccount({ ...provider, supportsConversationRollback } as never).rollsBack;
  assert.deepEqual([rollsBack(false), rollsBack(true), rollsBack()], [false, true, true]);
});

test("the ACP registry can be searched, from T3's saved copy when there is no network", async () => {
  const folder = join(fake.baseDir, "caches/acp-registry");
  mkdirSync(folder, { recursive: true });
  const entry = (id: string, name: string) => ({ id, name, version: "1.0.0", description: "d", distribution: { npx: { package: `${id}@1.0.0` } } });
  writeFileSync(join(folder, "registry.json"), JSON.stringify({ version: "1.0.0", agents: [entry("fake-one", "Fake One"), entry("other", "Other")] }));
  assert.deepEqual(await fake.chat.providers.searchRegistry!("fake"), [{ id: "fake-one", name: "Fake One", version: "1.0.0", description: "d" }]);
});

test("T3 updates a CLI that its vendor installed, once at a time, and refuses an unknown install", async () => {
  // T3 knows Codex's own install by this path, and updates it with `<path> update`.
  const bin = join(fake.baseDir, ".codex/packages/standalone/releases/one/bin");
  mkdirSync(bin, { recursive: true });
  const [cli, version, runs] = [join(bin, "codex"), join(bin, "version"), join(bin, "runs")];
  writeFileSync(version, "0.159.0");
  writeFileSync(cli, `#!/bin/sh
if [ "$1" = update ]; then echo run >> '${runs}'; sleep 1; [ -e '${bin}/fails' ] && { echo 'no space left' >&2; exit 1; }; printf 0.160.0 > '${version}'; exit 0; fi
FAKE_VERSION=$(cat '${version}') exec '${fake.cli}' "$@"
`);
  chmodSync(cli, 0o755);
  await fake.chat.providers.save({ account: "codex_up", driver: "codex", enabled: true, config: { binaryPath: cli, homePath: fake.folder("up", { email: "up@example.invalid" }) } });
  assert.equal((await checked("codex_up", "signed_in")).version, "0.159.0");
  const ended = () => eventually(async () => {
    const state = await fake.chat.providers.updateState("codex_up");
    return state.status === "running" ? undefined : state;
  }, "end of the update");

  // T3 finds how to update the CLI a moment after it reports the sign-in. Until then the engine refuses the update.
  const starts = await eventually(
    () =>
      Promise.all([fake.chat.providers.startUpdate("codex_up"), fake.chat.providers.startUpdate("codex_up")]).catch((error) => {
        if (error.code === "unsupported") return undefined;
        throw error;
      }),
    "a CLI that T3 can update",
  );
  assert.deepEqual(starts.map(({ status }) => status), ["running", "running"]);
  assert.equal((await ended()).status, "updated");
  assert.equal(readFileSync(runs, "utf8"), "run\n");
  assert.equal((await account("codex_up"))!.version, "0.160.0");

  writeFileSync(join(bin, "fails"), "");
  await fake.chat.providers.startUpdate("codex_up");
  const failed = await ended();
  assert.equal(failed.status, "failed");
  assert.ok(failed.message);

  await codex("codex_plain", fake.folder("plain", {}));
  await eventually(async () => ((await account("codex_plain"))?.installed ? true : undefined), "plain account");
  await assert.rejects(fake.chat.providers.startUpdate("codex_plain"), { code: "unsupported" });
});

test("an ACP agent from the registry gets the version that the registry lists, once, and says when the install fails", async (t) => {
  // A fake npm: T3 installs an agent's package with the first npm on its PATH.
  const bin = makeBaseDir();
  const runs = join(bin, "runs");
  writeFileSync(join(bin, "npm"), `#!/bin/sh
for last; do :; done
case "$1" in
  root) echo "$last/lib/node_modules" ;;
  prefix) echo "$last" ;;
  install)
    echo "$3" >> '${runs}'
    [ -e '${bin}/fails' ] && { echo 'no space left' >&2; exit 1; }
    mkdir -p "$last/bin" "$last/lib/node_modules/fake-one"
    echo '{"name":"fake-one","version":"2.0.0","bin":{"fake-one":"cli"}}' > "$last/lib/node_modules/fake-one/package.json"
    printf '#!/bin/sh\\nexec "%s" "%s"\\n' '${process.execPath}' '${join(adapterDir, "fake/providers-acp-agent.ts")}' > "$last/bin/fake-one"
    chmod +x "$last/bin/fake-one" ;;
esac
`);
  chmodSync(join(bin, "npm"), 0o755);
  const own = await startFakeAccounts({ PATH: `${bin}:/usr/bin:/bin` });
  t.after(() => own.stop());
  const folder = join(own.baseDir, "caches/acp-registry");
  mkdirSync(folder, { recursive: true });
  const agents = [{ id: "fake-one", name: "Fake One", version: "2.0.0", description: "d", distribution: { npx: { package: "fake-one@2.0.0" } } }];
  writeFileSync(join(folder, "registry.json"), JSON.stringify({ version: "1.0.0", agents }));
  // T3 can install the package when it looks at the new account, so npm fails from the start.
  writeFileSync(join(bin, "fails"), "");
  await own.chat.providers.save({
    account: "acp-one", driver: "acpRegistry", enabled: true, config: { source: "registry", agentId: "fake-one" },
    environment: [{ name: "FAKE_ACP_STATE", value: join(bin, "state"), secret: false }, { name: "FAKE_ACP_NO_LOGIN", value: "1", secret: false }],
  });
  const read = async () => (await own.chat.providers.list()).find((entry) => entry.account === "acp-one");
  await eventually(read, "registry account");
  const update = async () => {
    assert.equal((await own.chat.providers.startUpdate("acp-one")).status, "running");
    return eventually(async () => {
      const state = await own.chat.providers.updateState("acp-one");
      return state.status === "running" ? undefined : state;
    }, "end of the update");
  };

  assert.equal((await update()).status, "failed");
  rmSync(join(bin, "fails"));
  assert.deepEqual(await update(), { status: "updated", message: null });
  assert.equal((await read())!.version, "2.0.0");
  const installs = readFileSync(runs, "utf8");
  assert.deepEqual(await update(), { status: "updated", message: null });
  assert.equal(readFileSync(runs, "utf8"), installs);

  // T3 removes a program that it downloaded itself. The files of an npm package stay.
  const program = join(own.baseDir, "tools/fake-one/1.0.0/darwin-aarch64");
  mkdirSync(program, { recursive: true });
  await own.chat.providers.remove("acp-one");
  assert.equal(await read(), undefined);
  assert.equal(existsSync(program), false);
});

test("an ACP agent tells where the calls of its models go, and takes another server without giving the headers back", async () => {
  const file = join(fake.baseDir, "acp-servers.json");
  await agent("acp_servers", { FAKE_ACP_NO_LOGIN: "1", FAKE_ACP_SERVERS: file });
  await agent("acp_plain", { FAKE_ACP_NO_LOGIN: "1" });
  await eventually(async () => ((await account("acp_servers"))?.takesModelServers ? true : undefined), "an agent that takes model servers");
  await eventually(async () => ((await account("acp_plain"))?.takesModelServers === false ? true : undefined), "an agent without them");

  const { providers } = fake.chat;
  const off = (id: string, required: boolean) => ({ id, protocols: ["openai", "anthropic"], required, current: null });
  assert.deepEqual(await providers.modelServers("acp_servers"), [off("main", true), off("extra", false)]);
  const address = "http://127.0.0.1:9/v1";
  await providers.setModelServer({ account: "acp_servers", server: "extra", protocol: "openai", address, headers: { "x-key": "made-up-key" } });
  assert.deepEqual(JSON.parse(readFileSync(file, "utf8")).extra.headers, { "x-key": "made-up-key" });
  const saved = await providers.modelServers("acp_servers");
  assert.deepEqual(saved[1], { ...off("extra", false), current: { protocol: "openai", address } });
  assert.doesNotMatch(JSON.stringify([saved, await providers.list()]), /made-up-key/);
  await providers.disableModelServer("acp_servers", "extra");
  assert.deepEqual((await providers.modelServers("acp_servers"))[1], off("extra", false));

  await assert.rejects(providers.disableModelServer("acp_servers", "main"), (error: Error) => !/made-up-key/.test(error.message));
  await assert.rejects(providers.modelServers("acp_plain"));
  await assert.rejects(providers.modelServers("nobody"), { code: "not_found" });
});

test("an address that an ACP agent asks for in a chat waits for the user, and the chat goes on after it", async () => {
  await agent("acp_asks", { FAKE_ACP_NO_LOGIN: "1", FAKE_ACP_ASKS: "1" });
  await eventually(async () => ((await account("acp_asks"))?.installed ? true : undefined), "agent");
  await fake.chat.threads.create({ id: "asks", folder: fake.project, title: "asks", model: { account: "acp_asks", model: "default" }, permissionMode: "approval-required" });
  const view = watch(fake.chat, "asks");
  await fake.chat.turns.send("asks", { messageId: "asks-1", text: "hello" });
  const address = await eventually(async () => (await account("acp_asks"))?.signInAddress ?? undefined, "sign-in address");
  assert.deepEqual([address.url, address.message], ["https://example.invalid/chat", "Sign in to go on"]);
  assert.equal(await fake.chat.providers.acceptSignInAddress("acp_asks", "another"), false);
  assert.doesNotMatch(view.reply(), /page/);
  assert.equal(await fake.chat.providers.acceptSignInAddress("acp_asks", address.id), true);
  await view.until(() => /page opened/.exec(view.reply()) ?? undefined, "the rest of the turn");
  await eventually(async () => ((await account("acp_asks"))!.signInAddress === null ? true : undefined), "no address");
  view.stop();
});

test("only a CLI that T3 downloaded itself can be removed", async () => {
  const { providers } = fake.chat;
  await providers.save({ account: "codex_own", driver: "codex", enabled: true, config: { setupMode: "managed" } });
  await providers.save({ account: "codex_vendor", driver: "codex", enabled: true });
  await eventually(async () => ((await account("codex_own")) && (await account("codex_vendor")) ? true : undefined), "accounts");
  assert.deepEqual(await Promise.all(["codex_own", "codex_vendor", "claudeAgent", "acp_plain"].map((name) => providers.canRemoveInstall(name))), [true, false, false, false]);
  await assert.rejects(providers.removeInstall("codex_vendor"), (error: Error) => /Skynet did not install this CLI/.test(error.message));
  await providers.removeInstall("codex_own");
  assert.equal(existsSync(join(fake.baseDir, OWN_CODEX)), false);
  assert.equal(await providers.canRemoveInstall("codex_own"), false);
});

test("a report to the maker of the CLI goes through the CLI, with the logs of that chat", async () => {
  const folder = fake.folder("maker", { email: "maker@example.invalid", answers: true });
  await codex("codex_maker", folder);
  await checked("codex_maker", "signed_in");
  await fake.chat.threads.create({ id: "maker", folder: fake.project, title: "maker", model: { account: "codex_maker", model: "fake-model" }, permissionMode: "full-access" });
  const view = watch(fake.chat, "maker");
  await fake.chat.turns.send("maker", { messageId: "maker-1", text: "hi" });
  await view.frame("turn_end");
  assert.ok(!existsSync(join(folder, "uploads.log")), "nothing goes out before the user asks");
  assert.deepEqual(await fake.chat.requests.sendToMaker("maker", "It is slow."), { id: "feedback-1" });
  assert.deepEqual(JSON.parse(readFileSync(join(folder, "uploads.log"), "utf8")), { classification: "bug", includeLogs: true, reason: "It is slow.", threadId: "native-thread" });
  view.stop();
});
