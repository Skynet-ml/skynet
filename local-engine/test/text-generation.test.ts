/** The model for titles and commit texts, and a new title for a chat, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("the chosen model writes the new title, and T3 keeps the choice", async () => {
  const { textGeneration, threads } = run.chat;
  const chat = await run.open("titled");
  await chat.send("[[say:hello]]");
  await chat.ends(1);
  const { choices } = await textGeneration.get();
  assert.ok(choices.some(({ account, models }) => account === "turns_b" && models.length > 0), JSON.stringify(choices));

  const model = { account: "turns_b", model: "large" };
  await textGeneration.set(model);
  const saved = (await textGeneration.get()).model;
  assert.deepEqual({ account: saved.account, model: saved.model }, model);
  assert.equal(await threads.regenerateTitle("titled"), "Title by agent-b,large");
  assert.equal((await threads.list()).find(({ id }) => id === "titled")?.title, "Title by agent-b,large");
});

test("a CLI that gives no title leaves the old one, and the call fails", async () => {
  const chat = await run.open("untitled");
  await chat.send("[[no-title]]");
  await chat.ends(1);
  await run.chat.textGeneration.set({ account: "turns_a", model: "small" });
  await assert.rejects(run.chat.threads.regenerateTitle("untitled"), { code: "refused" });
  assert.equal((await run.chat.threads.list()).find(({ id }) => id === "untitled")?.title, "untitled");
  await assert.rejects(run.chat.threads.regenerateTitle("missing"), { code: "not_found" });
});

test("a model without an account changes nothing", async () => {
  const before = await run.chat.textGeneration.get();
  await assert.rejects(run.chat.textGeneration.set({ account: "", model: "x" }), { code: "invalid" });
  assert.deepEqual(await run.chat.textGeneration.get(), before);
});
