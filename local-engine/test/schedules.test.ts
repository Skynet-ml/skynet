/** Scheduled tasks and webhooks on a real server: save, list, run, a signed request, and the stored requests. */
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import type { ScheduledTaskInfo, ScheduledTaskInput, ScheduledTaskList } from "../src/types.ts";
import { FAKE_ACCOUNT, startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
let list: ScheduledTaskList | undefined;
let stop: () => void;

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  folder = join(started.baseDir, "project");
  mkdirSync(folder);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  stop = chat.schedules.watch(
    (next) => (list = next),
    (error) => assert.fail(error),
  );
});
after(async () => {
  stop?.();
  await chat?.close();
  await sidecar?.stop();
});

async function until<T>(find: () => T | undefined | false | Promise<T | undefined | false>, what: string): Promise<T> {
  for (let attempt = 0; attempt < 120; attempt++) {
    const value = await find();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`No ${what}. The list is ${JSON.stringify(list)}`);
}

const task = (id: string, ok: (task: ScheduledTaskInfo) => boolean = () => true) => until(() => list?.tasks.find((item) => item.id === id && ok(item)), `task ${id}`);

const draft = (changes: Partial<ScheduledTaskInput>): ScheduledTaskInput => ({
  title: "Check",
  prompt: "[[say:done]]",
  enabled: true,
  folder,
  chatId: null,
  destination: "new_thread",
  sendMode: "queue",
  workspace: { type: "root" },
  model: { account: FAKE_ACCOUNT, model: "default" },
  permissionMode: "approval-required",
  interactionMode: "default",
  gateScript: null,
  rule: { type: "interval", everyMs: 3_600_000 },
  ...changes,
});

test("a task saves, runs by hand in a new chat, pauses, changes and goes away", async () => {
  const saved = await chat.schedules.save(draft({}));
  assert.deepEqual([saved.folder, saved.destination, saved.lastRunStatus, saved.webhook, saved.createdInChatId], [folder, "new_thread", "never", null, null]);
  assert.ok((await task(saved.id)).nextRunAt);
  assert.ok(list?.timeZone);

  await chat.schedules.runNow(saved.id);
  await task(saved.id, (item) => item.lastRunStatus === "succeeded");
  const chats = await chat.threads.list();
  assert.ok(chats.some((item) => item.folder === folder && item.permissionMode === "approval-required"), "the run made a chat");

  await chat.schedules.setEnabled(saved.id, false);
  assert.equal((await task(saved.id, (item) => !item.enabled)).nextRunAt, null);

  const { id } = saved;
  await chat.schedules.save(draft({ id, title: "Daily", enabled: false, gateScript: "true", rule: { type: "fixed_time", time: "07:30", weekdays: [0, 3] } }));
  const changed = await task(id, (item) => item.title === "Daily");
  assert.deepEqual([changed.rule, changed.gateScript], [{ type: "fixed_time", time: "07:30", weekdays: [0, 3] }, "true"]);
  await chat.schedules.save(draft({ id, title: "Daily", enabled: false }));
  await task(id, (item) => item.gateScript === null);

  await chat.schedules.remove(id);
  await until(() => list?.tasks.every((item) => item.id !== id), "removed task");
  await assert.rejects(chat.schedules.save(draft({ id })), "a save must not bring a removed task back");
});

test("a task goes on in one chat, and lets go of it", async () => {
  await chat.threads.create({ id: "home", folder, title: "Home", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  const bound = await chat.schedules.save(draft({ chatId: "home", destination: "continue", sendMode: "auto" }));
  assert.deepEqual([bound.chatId, bound.destination, bound.sendMode], ["home", "continue", "auto"]);
  const free = await chat.schedules.save(draft({ id: bound.id }));
  assert.deepEqual([free.chatId, free.destination, free.sendMode], [null, "new_thread", "queue"]);
  await assert.rejects(chat.schedules.save(draft({ chatId: "nobody", destination: "continue" })), { code: "not_found" });
  await assert.rejects(chat.schedules.save(draft({ permissionMode: undefined as never })), { code: "invalid" });
});

test("a webhook checks the signature, keeps the requests and never gives its secret back", async () => {
  const signature = { header: "x-hub-signature-256", encoding: "hex", prefix: "sha256=" } as const;
  const rule = { type: "webhook", signature, maxAgeMinutes: null } as const;
  await assert.rejects(chat.schedules.save(draft({ rule })), { code: "invalid" });
  const saved = await chat.schedules.save(
    draft({
      prompt: "[[say:{{body.name}} {{body.gone}}]]",
      rule: { ...rule, signature: { ...signature, secret: "top-secret" }, filters: [{ path: "body.action", op: "equals", value: "go" }] },
    }),
  );
  assert.equal(saved.webhook?.hasSecret, true);
  assert.equal(saved.webhook.public, false, "no T3 Connect here");
  assert.ok(!JSON.stringify(saved).includes("top-secret"));
  assert.ok(saved.webhook.url.startsWith(sidecar.httpBaseUrl));

  // A save without the secret and the filters keeps both.
  const { id } = saved;
  await chat.schedules.save(draft({ id, title: "Hook", prompt: saved.prompt, rule }));
  const kept = await task(id, (item) => item.title === "Hook");
  assert.ok(kept.webhook?.hasSecret && kept.rule.type === "webhook" && kept.rule.filters.length === 1);

  const post = async (body: string, secret: string) => {
    const digest = createHmac("sha256", secret).update(body).digest("hex");
    return fetch(saved.webhook!.url, { method: "POST", body, headers: { "content-type": "application/json", "x-hub-signature-256": `sha256=${digest}` } });
  };
  await post('{"action":"go","name":"Ada"}', "wrong");
  await post('{"action":"no"}', "top-secret");
  await post('{"action":"go","name":"Ada"}', "top-secret");
  const deliveries = await until(async () => {
    const all = await chat.schedules.deliveries(id);
    return all.some(({ outcome }) => outcome === "accepted") && all;
  }, "accepted request");
  assert.deepEqual(new Set(deliveries.map(({ outcome }) => outcome)), new Set(["accepted", "filtered", "rejected_signature"]));
  const accepted = await chat.schedules.delivery(id, deliveries.find(({ outcome }) => outcome === "accepted")!.id);
  assert.match(accepted.prompt ?? "", /Ada/);
  assert.equal(accepted.body, '{"action":"go","name":"Ada"}');
  assert.deepEqual([accepted.signatureVerified, accepted.missingFields.length], [true, 1]);

  const rotated = await chat.schedules.rotateWebhook(id);
  assert.notEqual(rotated.webhook?.url, saved.webhook.url);
  assert.equal((await fetch(saved.webhook.url, { method: "POST", body: "{}" })).ok, false, "the old address is dead");
});
