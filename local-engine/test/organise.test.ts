/** Done, snooze, groups, tags and their settings, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { startTurnsChat } from "../fake/turns-chat.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

const facts = async (chatId: string) => {
  const chat = (await run.chat.threads.list()).find(({ id }) => id === chatId);
  assert.ok(chat);
  const { done, wakesAt, group, tags } = chat;
  return { done, wakesAt, group, tags };
};
const FRESH = { done: false, wakesAt: null, group: null, tags: [] };
const inAnHour = () => new Date(Date.now() + 3_600_000).toISOString();

test("done and open again", async () => {
  await run.open("done");
  assert.deepEqual(await facts("done"), FRESH);
  await run.chat.organise.snooze("done", inAnHour());
  await run.chat.organise.setDone("done", true);
  assert.deepEqual(await facts("done"), { ...FRESH, done: true });
  await run.chat.organise.setDone("done", true);
  await run.chat.organise.setDone("done", false);
  assert.deepEqual(await facts("done"), FRESH);
});

test("the engine leaves one chat open, or follows the settings again", async () => {
  const autoDone = async () => (await run.chat.threads.list()).find(({ id }) => id === "stays")?.autoDone;
  await run.open("stays");
  assert.equal(await autoDone(), true);
  await run.chat.organise.setAutoDone("stays", false);
  await run.chat.organise.setAutoDone("stays", false);
  assert.equal(await autoDone(), false);
  await run.chat.organise.setAutoDone("stays", true);
  assert.equal(await autoDone(), true);
  await assert.rejects(run.chat.organise.setAutoDone("nothing", false), { code: "not_found" });
});

test("snooze until a time, and wake", async () => {
  await run.open("snooze");
  const until = inAnHour();
  await run.chat.organise.snooze("snooze", until);
  assert.equal((await facts("snooze")).wakesAt, until);
  await run.chat.organise.snooze("snooze");
  await run.chat.organise.snooze("snooze");
  assert.equal((await facts("snooze")).wakesAt, null);
  for (const wrong of ["", "soon", "2020-01-01T00:00:00.000Z"]) {
    await assert.rejects(run.chat.organise.snooze("snooze", wrong), { code: "invalid" });
  }
});

test("a chat that asks comes back before its time", async () => {
  const chat = await run.open("asks");
  await run.chat.organise.snooze("asks", inAnHour());
  await chat.send("[[tool:edit]]");
  // The message alone wakes the chat, so wait for the question itself.
  const asks = async () => (await run.chat.threads.list()).find(({ id }) => id === "asks")?.needsAnswer;
  for (let tries = 0; !(await asks()) && tries < 100; tries++) await sleep(100);
  assert.equal(await asks(), true);
  assert.equal((await facts("asks")).wakesAt, null);
  // T3 cannot end a chat that waits for the user, nor hide it.
  await assert.rejects(run.chat.organise.setDone("asks", true), { code: "refused" });
  await assert.rejects(run.chat.organise.snooze("asks", inAnHour()), { code: "refused" });
});

test("two chats share a group by its name, and leave it", async () => {
  await run.open("g1");
  await run.open("g2");
  await run.chat.organise.setGroup("g1", "  Launch ");
  await run.chat.organise.setGroup("g2", "Launch");
  assert.deepEqual([(await facts("g1")).group, (await facts("g2")).group], ["Launch", "Launch"]);
  await run.chat.organise.setGroup("g1");
  assert.deepEqual([(await facts("g1")).group, (await facts("g2")).group], [null, "Launch"]);
  for (const wrong of ["  ", "a\nb", "x".repeat(81)]) await assert.rejects(run.chat.organise.setGroup("g1", wrong), { code: "invalid" });
});

test("tags", async () => {
  await run.open("tags");
  await run.chat.organise.setTag("tags", "urgent", true);
  await run.chat.organise.setTag("tags", "later", true);
  await run.chat.organise.setTag("tags", "urgent", true);
  assert.deepEqual((await facts("tags")).tags, ["urgent", "later"]);
  await run.chat.organise.setTag("tags", "urgent", false);
  assert.deepEqual((await facts("tags")).tags, ["later"]);
  await assert.rejects(run.chat.organise.setTag("tags", " ", true), { code: "invalid" });
});

test("the settings start with Sunday, and T3 keeps each change", async () => {
  const { organise } = run.chat;
  const first = await organise.settings();
  assert.deepEqual([first.doneAfterDays, first.doneOnMerge, first.snoozeChoices.length], [7, true, 5]);
  assert.deepEqual(first.snoozeChoices.at(-1), { kind: "at", day: "sunday", time: "09:00" });
  assert.deepEqual(await organise.changeSettings({ doneAfterDays: null }), { ...first, doneAfterDays: null });
  assert.equal((await organise.changeSettings({ doneOnMerge: false })).doneAfterDays, null);
  // T3's own default list, but the user made it: Monday stays Monday.
  const monday = [...first.snoozeChoices.slice(0, -1), { kind: "at", day: "monday", time: "09:00" } as const];
  const saved = await organise.changeSettings({ snoozeChoices: monday });
  assert.deepEqual(new Set(saved.snoozeChoices.map((choice) => JSON.stringify(choice))), new Set(monday.map((choice) => JSON.stringify(choice))));
  assert.deepEqual(await organise.settings(), saved);
  await assert.rejects(organise.changeSettings({ doneAfterDays: 0 }), { code: "invalid" });
  await assert.rejects(organise.changeSettings({ snoozeChoices: [{ kind: "after", minutes: 0 }] }));
  assert.deepEqual(await organise.settings(), saved);
});

test("the pull request rule, the snooze at a limit and the hidden tags", async () => {
  const { organise } = run.chat;
  const first = await organise.settings();
  assert.deepEqual([first.keepWithPullRequest, first.snoozeAtLimit, first.hideTagged, first.hiddenTags], [false, false, false, []]);
  const change = { keepWithPullRequest: true, snoozeAtLimit: true, hideTagged: true, hiddenTags: ["later", "test runs"] };
  assert.deepEqual(await organise.changeSettings({ ...change, hiddenTags: [" later ", "test runs", "later"] }), { ...first, ...change });
  assert.deepEqual(await organise.settings(), { ...first, ...change });
  await assert.rejects(organise.changeSettings({ hiddenTags: ["two\nlines"] }), { code: "invalid" });
  assert.deepEqual((await organise.changeSettings({ hiddenTags: [] })).hiddenTags, []);
});

test("a chat that does not exist", async () => {
  await assert.rejects(run.chat.organise.setDone("nothing", true), { code: "not_found" });
});
