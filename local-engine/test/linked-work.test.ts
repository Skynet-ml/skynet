/** The scheduled tasks and the old CLI sessions of a linked computer, with two engines that have a fake CLI. */
import assert from "node:assert/strict";
import { mkdirSync, readdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, startSidecar, type LocalChat, LocalChatError, type Sidecar } from "../src/index.ts";
import { linkedChatId } from "../src/linked-engine.ts";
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

interface Pair { here: LocalChat; there: LocalChat; sidecar: Sidecar; base: string; folder: string; state: string }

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
    await work({ here: chats[0]!, there: chats[1]!, sidecar: sidecars[1]!, base, folder, state });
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
    await assert.rejects(tasks.save(env, draft(wrong)), code("invalid"));
    await assert.rejects(tasks.branches(env, wrong), code("invalid"));
    await assert.rejects(tasks.save(env, draft(folder, { workspace: { type: "existing_worktree", worktreePath: wrong } })), code("invalid"));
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

test("an old session of a linked computer opens there as a safe chat", { timeout: 240_000 }, () =>
  pair(async (two) => {
    const { here, there, state, folder } = two;
    const env = await link(two);
    const found = (await here.linkedImport.scan(env)).find((session) => session.folder === folder);
    assert.ok(found, "session of the linked computer");
    assert.equal((await here.linkedImport.import(env, ["not in the scan"]))[0]?.chatId, null);
    const [result] = await here.linkedImport.import(env, [found.id]);
    assert.ok(result?.chatId?.startsWith(`link:${encodeURIComponent(env)}:`), JSON.stringify(result));
    const chats = await until(async () => ((list) => list.length > 0 && list)(await there.threads.list()), "chat there");
    assert.equal(linkedChatId(env, chats[0]!.id), result!.chatId);
    assert.notEqual(chats[0]!.permissionMode, "full-access");
    assert.deepEqual(await here.threads.list(), []);
    // The file of this computer names no path and no id of the other computer.
    const files = readdirSync(state).filter((name) => name.startsWith("skynet-linked-imports-"));
    assert.equal(files.length, 1);
    for (const name of files) assert.match(name, /^skynet-linked-imports-[0-9a-f]{32}\.json$/);
    for (const name of files) assert.ok(!readFileSync(join(state, name), "utf8").includes(folder));
  }, (home, folder) => {
    const at = new Date(Date.now() - 600_000).toISOString();
    const dir = join(home, ".codex/sessions/2026/12/01");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, `rollout-2026-12-01T10-00-00-${sessionId}.jsonl`), [
      { type: "session_meta", timestamp: at, payload: { id: sessionId, cwd: folder, timestamp: at } },
      { type: "response_item", timestamp: at, payload: { type: "message", role: "user", content: [{ type: "input_text", text: "old question" }] } },
      { type: "response_item", timestamp: at, payload: { type: "message", role: "assistant", content: [{ type: "output_text", text: "old answer" }] } },
    ].map((line) => `${JSON.stringify(line)}\n`).join(""));
  }));
