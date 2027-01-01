/** The scheduled tasks and the old CLI sessions of a linked computer, with two engines that have a fake CLI. */
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { T3Connection } from "../src/connection.ts";
import { openLocalChat, startSidecar, type LocalChat, LocalChatError, type Sidecar } from "../src/index.ts";
import { linkedChatId } from "../src/linked-engine.ts";
import { PendingImports } from "../src/pending-imports.ts";
import type { ScheduledTaskInput, ScheduledTaskList } from "../src/types.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

const model = { account: FAKE_ACCOUNT, model: "default" };
const reason = (wanted: string) => (error: LocalChatError) => (assert.equal(error.reason, wanted, String(error)), true);
const code = (wanted: string) => (error: LocalChatError) => (assert.equal(error.code, wanted, String(error)), true);

async function until<T>(find: () => T | undefined | false | null | Promise<T | undefined | false | null>, what: string): Promise<T> {
  for (let tries = 300; tries > 0; tries--) {
    const value = await find();
    if (value) return value;
    await sleep(100);
  }
  assert.fail(`No ${what}.`);
}

interface Pair { here: LocalChat; there: LocalChat; sidecar: Sidecar; base: string; folder: string; state: string; restart: () => Promise<LocalChat> }

/** `here` is linked to `there`. The fake sessions of `prepare` are in the home folder of `there`. */
async function pair(work: (pair: Pair) => Promise<void>, prepare: (home: string, folder: string) => void = () => {}): Promise<void> {
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  try {
    const state = makeBaseDir();
    let base = "";
    let folder = "";
    for (const index of [0, 1]) {
      base = makeBaseDir();
      // T3 never offers a folder inside its own data folder.
      folder = join(realpathSync(makeBaseDir()), "app");
      mkdirSync(folder);
      const options = sidecarOptions(base);
      if (index === 1) prepare(options.env!.HOME!, folder);
      const providerInstances = { ...options.initialSettings!.providerInstances as object, codex: { driver: "codex", enabled: true, config: { binaryPath: join(base, "no-such-cli") } } };
      const sidecar = await startSidecar({ ...options, initialSettings: { providerInstances }, env: { ...options.env, NODE_OPTIONS: `--require ${join(adapterDir, "fake/idle-computer.cjs")}` } });
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, ...(index === 0 ? { stateFile: join(state, "state.json") } : {}) }));
    }
    const restart = async () => {
      await chats[0]!.close();
      return (chats[0] = await openLocalChat({ httpBaseUrl: sidecars[0]!.httpBaseUrl, credential: sidecars[0]!.bootstrapToken, stateFile: join(state, "state.json") }));
    };
    await work({ here: chats[0]!, there: chats[1]!, sidecar: sidecars[1]!, base, folder, state, restart });
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
  }
}

const link = async ({ here, there, sidecar }: Pair, access: "full-access" | "auto" = "full-access") =>
  (await here.computerLinks.connect((await there.computerLinks.invite({ address: sidecar.httpBaseUrl, access })).code)).environmentId;

const draft = (folder: string, changes: Partial<ScheduledTaskInput> = {}): ScheduledTaskInput => ({
  title: "Check", prompt: "[[say:done]]", enabled: true, folder, chatId: null, destination: "new_thread", sendMode: "queue", workspace: { type: "root" },
  model, permissionMode: "approval-required", interactionMode: "default", gateScript: null, rule: { type: "interval", everyMs: 3_600_000 }, ...changes,
});

test("a task of a linked computer saves, runs, pauses and goes away there", { timeout: 240_000 }, () =>
  pair(async (two) => {
    const { here, there, folder, base } = two;
    await there.threads.create({ id: "one", folder, title: "First there", model, permissionMode: "auto" });
    const env = await link(two);
    const tasks = here.linkedSchedules;

    const choices = await until(async () => ((found) => found.chats.length > 0 && found)(await tasks.choices(env)), "chat there");
    assert.deepEqual(choices.folders, [folder]);
    assert.deepEqual(choices.chats.map(({ id, title }) => [id, title]), [[linkedChatId(env, "one"), "First there"]]);
    assert.ok(choices.accounts.some(({ account }) => account === FAKE_ACCOUNT));

    let list: ScheduledTaskList | undefined;
    const errors: LocalChatError[] = [];
    const stop = tasks.watch(env, (next) => (list = next), (error) => errors.push(error));
    await until(() => list, "list");
    const saved = await tasks.save(env, draft(folder));
    assert.equal(saved.folder, folder);
    await until(() => list?.tasks.some(({ id }) => id === saved.id), "task in the list");
    await tasks.runNow(env, saved.id);
    await until(() => list?.tasks.some(({ id, lastRunStatus }) => id === saved.id && lastRunStatus === "succeeded"), "run");
    await tasks.setEnabled(env, saved.id, false);
    await until(() => list?.tasks.some(({ id, enabled }) => id === saved.id && !enabled), "pause");

    // The task of a chat names the chat as the list of chats does, and takes that id back.
    const chatId = linkedChatId(env, "one");
    const own = await tasks.save(env, draft(folder, { chatId, destination: "continue" }));
    assert.equal(own.chatId, chatId);
    for (const bad of ["one", linkedChatId("other", "one")]) await assert.rejects(tasks.save(env, draft(folder, { chatId: bad, destination: "continue" })), code("invalid"));

    // A wrong folder makes no project there, and nothing of this came to this computer.
    const wrong = join(base, "wrong");
    mkdirSync(wrong);
    await assert.rejects(tasks.save(env, draft(wrong)), { code: "invalid", reason: "no_project" });
    await assert.rejects(tasks.branches(env, wrong), { code: "invalid", reason: "no_project" });
    await assert.rejects(tasks.save(env, draft(folder, { workspace: { type: "existing_worktree", worktreePath: wrong } })), { code: "invalid", reason: "no_worktree" });
    assert.deepEqual((await tasks.choices(env)).folders, [folder]);
    await assert.rejects(tasks.remove("", saved.id), code("invalid"));

    await tasks.remove(env, saved.id);
    await until(() => list && !list.tasks.some(({ id }) => id === saved.id), "end of the task");
    assert.deepEqual(errors, []);
    stop();
  }));

test("a webhook task of a linked computer gives its address and its requests", { timeout: 240_000 }, () =>
  pair(async (two) => {
    const { here, there, folder, sidecar } = two;
    await there.threads.create({ id: "one", folder, title: "First there", model, permissionMode: "auto" });
    const env = await link(two);
    const saved = await here.linkedSchedules.save(env, draft(folder, { rule: { type: "webhook", signature: null, maxAgeMinutes: null } }));
    assert.equal(new URL(saved.webhook!.url).origin, new URL(sidecar.httpBaseUrl).origin);
    const next = await here.linkedSchedules.rotateWebhook(env, saved.id);
    assert.notEqual(next.webhook!.url, saved.webhook!.url);
    assert.deepEqual(await here.linkedSchedules.deliveries(env, saved.id), []);
  }));

test("a stranger, a weak link and a stopped computer are refused, and the list says that the link is down", { timeout: 240_000 }, () =>
  pair(async (two) => {
    const { here, sidecar, folder } = two;
    await assert.rejects(here.linkedSchedules.choices("nobody"), reason("not_linked"));
    await assert.rejects(here.linkedImport.scan("nobody"), reason("not_linked"));
    const weak = await link(two, "auto");
    await assert.rejects(here.linkedSchedules.save(weak, draft(folder)), reason("needs_full_access"));
    await assert.rejects(here.linkedImport.scan(weak), reason("needs_full_access"));
    const env = await link(two);
    let seen = 0;
    const errors: LocalChatError[] = [];
    here.linkedSchedules.watch(env, () => seen++, (error) => errors.push(error));
    await until(() => seen, "list");
    await sidecar.stop();
    await until(() => errors.length, "end of the list");
    await sleep(300);
    assert.deepEqual(errors.map((error) => error.reason), ["offline"]);
    await assert.rejects(here.linkedSchedules.choices(env), reason("offline"));
    await assert.rejects(here.linkedImport.scan(env), reason("offline"));
  }));

const sessionId = "0199b1a5-7c11-7f00-8a00-00000000c0de";
const importedId = (session: string) => `import:codex:${session}`;

const writeSession = (home: string, folder: string, session = sessionId) => {
  const at = new Date(Date.now() - 600_000).toISOString();
  const dir = join(home, ".codex/sessions/2026/12/01");
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, `rollout-2026-12-01T10-00-00-${session}.jsonl`), [
    { type: "session_meta", timestamp: at, payload: { id: session, cwd: folder, timestamp: at } },
    { type: "response_item", timestamp: at, payload: { type: "message", role: "user", content: [{ type: "input_text", text: "old question" }] } },
    { type: "response_item", timestamp: at, payload: { type: "message", role: "assistant", content: [{ type: "output_text", text: "old answer" }] } },
  ].map((line) => `${JSON.stringify(line)}\n`).join(""));
};

const records = (state: string) => readdirSync(state).filter((name) => name.startsWith("skynet-linked-imports-"));
const importAll = async (here: LocalChat, env: string, folder: string) => {
  const found = (await here.linkedImport.scan(env)).find((session) => session.folder === folder);
  assert.ok(found, "session of the linked computer");
  return here.linkedImport.import(env, [found.id]);
};
const modeThere = async (there: LocalChat, session = sessionId) => (await there.threads.list()).find(({ id }) => id === importedId(session))?.permissionMode;
const isFlagged = async (here: LocalChat, env: string) => (await here.computerLinks.list()).find(({ environmentId }) => environmentId === env)?.unfinishedImport;

/** The link drops at each change of a mode, after T3 made the chats. `hold` lets the change wait, and `repair` lets it go. */
function breakLink(t: TestContext) {
  const real = T3Connection.prototype.command;
  let state: "drop" | "hold" | "work" = "drop";
  const held = Promise.withResolvers<void>();
  let drops = 0;
  t.mock.method(T3Connection.prototype, "command", async function (this: T3Connection, command: Parameters<typeof real>[0]) {
    if (command.type === "thread.runtime-mode.set" && state === "drop") {
      drops++;
      await this.close();
      throw new LocalChatError("disconnected", "The link dropped.");
    }
    if (command.type === "thread.runtime-mode.set" && state === "hold") await held.promise;
    return real.call(this, command);
  });
  return {
    drops: () => drops,
    hold: () => void (state = "hold"),
    repair: () => {
      state = "work";
      held.resolve();
    },
  };
}

test("an old session of a linked computer opens there as a safe chat", { timeout: 240_000 }, () =>
  pair(async (two) => {
    const { here, there, state, folder } = two;
    const env = await link(two);
    assert.equal((await here.linkedImport.import(env, ["not in the scan"]))[0]?.chatId, null);
    const [result] = await importAll(here, env, folder);
    assert.equal(result?.chatId, linkedChatId(env, importedId(sessionId)), JSON.stringify(result));
    assert.equal(await modeThere(there), "approval-required");
    assert.deepEqual(await here.threads.list(), []);
    // The import is complete, so later imports of the person there are their own.
    assert.deepEqual(records(state), []);
    assert.equal(await isFlagged(here, env), false);
  }, writeSession));

test("the link drops between the import and the mode change: no turn starts from here, and the mode changes without a call", { timeout: 240_000 }, (t) =>
  pair(async (two) => {
    const { here, there, state, folder } = two;
    const env = await link(two);
    const paused = await there.schedules.save(draft(folder, { title: "Paused", chatId: null, enabled: false }));
    const broken = breakLink(t);
    const [result] = await importAll(here, env, folder);
    assert.ok(result?.error && result.chatId === null, JSON.stringify(result));
    assert.ok(broken.drops() > 0);
    broken.hold();
    assert.equal(await modeThere(there), "full-access", "this is the gap");
    assert.equal(await isFlagged(here, env), true);
    // The file names no path and no id of the other computer.
    const [name, ...more] = records(state);
    assert.deepEqual(more, []);
    assert.match(name!, /^skynet-linked-imports-[0-9a-f]{32}\.json$/);
    const text = readFileSync(join(state, name!), "utf8");
    assert.ok(!text.includes(folder) && !text.includes(env));

    const chatId = linkedChatId(env, importedId(sessionId));
    await assert.rejects(here.movedChat.send(chatId, { messageId: "early", text: "no" }), { code: "refused", reason: "import_unfinished", message: /not confirmed/ });
    await assert.rejects(here.movedChat.setPermissionMode(chatId, "full-access"), { code: "refused", reason: "import_unfinished", message: /not confirmed/ });
    await assert.rejects(here.linkedSchedules.save(env, draft(folder, { chatId, destination: "continue" })), { code: "refused", reason: "import_unfinished", message: /not confirmed/ });
    // A schedule that the person there made for the chat starts no turn from here either. To turn it off always works.
    const own = await there.schedules.save(draft(folder, { chatId: importedId(sessionId), destination: "continue" }));
    await assert.rejects(here.linkedSchedules.runNow(env, own.id), { code: "refused", reason: "import_unfinished", message: /not confirmed/ });
    await here.linkedSchedules.setEnabled(env, own.id, false);
    await assert.rejects(here.linkedSchedules.setEnabled(env, own.id, true), { code: "refused", reason: "import_unfinished", message: /not confirmed/ });
    await here.linkedSchedules.setEnabled(env, paused.id, true);
    broken.repair();
    await until(async () => (await modeThere(there)) === "approval-required", "safe mode");
  }, writeSession));

test("the app stops between the import and the mode change: the next start changes the mode without a call", { timeout: 240_000 }, (t) =>
  pair(async (two) => {
    const { here, there, state, folder, restart } = two;
    const env = await link(two);
    const broken = breakLink(t);
    await importAll(here, env, folder);
    await here.close();
    assert.equal(await modeThere(there), "full-access", "this is the gap");
    assert.equal(records(state).length, 1);
    broken.repair();
    const next = await restart();
    await until(async () => (await modeThere(there)) === "approval-required", "safe mode after the start");
    // T3 could still write a chat of the broken import, so the record stays for some time.
    assert.equal(await isFlagged(next, env), true);
  }, writeSession));

test("an unlink keeps the record of an unfinished import, and a new link ends it", { timeout: 240_000 }, (t) =>
  pair(async (two) => {
    const { here, there, state, folder } = two;
    const env = await link(two);
    const broken = breakLink(t);
    await importAll(here, env, folder);
    assert.equal((await here.computerLinks.disconnect(env)).unfinishedImport, true);
    assert.equal(await modeThere(there), "full-access", "the link is gone before the change");
    assert.equal(records(state).length, 1);
    broken.repair();
    assert.equal(await link(two), env);
    await until(async () => (await modeThere(there)) === "approval-required", "safe mode after the new link");
  }, writeSession));

test("an unlink first ends the import when the computer answers", { timeout: 240_000 }, (t) =>
  pair(async (two) => {
    const { here, there, folder } = two;
    const env = await link(two);
    const broken = breakLink(t);
    await importAll(here, env, folder);
    broken.repair();
    await here.computerLinks.disconnect(env);
    assert.equal(await modeThere(there), "approval-required");
  }, writeSession));

test("a repeat of a broken import makes its chats safe, and keeps a later choice of the user", { timeout: 240_000 }, (t) => {
  let home = "";
  return pair(async (two) => {
    const { here, there, folder } = two;
    const env = await link(two);
    const broken = breakLink(t);
    await importAll(here, env, folder);
    broken.repair();
    const second = "0199b1a5-7c11-7f00-8a00-00000000c0df";
    writeSession(home, folder, second);
    const results = await importAll(here, env, folder);
    assert.deepEqual(results.map(({ chatId }) => chatId), [linkedChatId(env, importedId(second))]);
    assert.equal(await modeThere(there, second), "approval-required");
    await until(async () => (await modeThere(there)) === "approval-required", "safe mode of the first chat");
    await here.movedChat.setPermissionMode(linkedChatId(env, importedId(sessionId)), "full-access");
    await until(async () => (await modeThere(there)) === "full-access", "choice of the user");
    await sleep(1_000);
    assert.equal(await modeThere(there), "full-access");
  }, (at, folder) => writeSession((home = at), folder));
});

test("the record of a broken import goes away only when each chat is safe and no late chat can come", async () => {
  const file = join(makeBaseDir(), "imports.json");
  const modes = new Map<string, string>();
  const listeners = new Set<() => void>();
  let works = false;
  let state = "connected";
  const changed = () => listeners.forEach((listener) => listener());
  const context = {
    connection: {
      get state() { return state; },
      onState: () => () => {},
      command: async ({ threadId, runtimeMode }: { threadId: string; runtimeMode: string }) => {
        if (!works) throw new LocalChatError("disconnected", "off");
        modes.set(threadId, runtimeMode);
      },
    },
    shell: {
      ready: async () => {},
      onChange: (listener: () => void) => (listeners.add(listener), () => listeners.delete(listener)),
      summaries: () => [...modes.keys()].map((id) => ({ id })),
      thread: (id: string) => ({ projectId: "p", runtimeMode: modes.get(id) }),
      until: async (find: () => unknown) => find(),
    },
  } as unknown as ConstructorParameters<typeof PendingImports>[0];
  const pending = new PendingImports(context, file, 300);
  const end = pending.begin("p");
  modes.set("import:one", "full-access");
  changed();
  await sleep(400);
  changed();
  assert.ok(existsSync(file) && !pending.confirmed, "the import runs");
  end(false);
  await sleep(400);
  changed();
  await sleep(10);
  assert.ok(existsSync(file) && !pending.confirmed, "a chat is not safe");
  works = true;
  state = "reconnecting";
  changed();
  await sleep(10);
  changed();
  assert.ok(pending.confirmed && existsSync(file), "no connection, so the list can be old");
  state = "connected";
  changed();
  assert.ok(!existsSync(file));
  // A record of an ended session must not write over the file of the next one.
  const next = pending.begin("p");
  pending.close();
  assert.throws(() => pending.begin("q"), { code: "disconnected" });
  next(false);
  assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { p: ["import:one"] });
});
