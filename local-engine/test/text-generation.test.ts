/** The model for titles and commit texts, and a new title for a chat, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTextApi } from "../fake/text-api.ts";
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

test("the rules for titles, branches and commits stay, and a wrong one changes nothing", async () => {
  const { textGeneration } = run.chat;
  const first = await textGeneration.rules();
  assert.deepEqual(first, {
    titleInstructions: "",
    commitModel: null,
    commitStyle: { mode: "repo_conventions", instructions: "", useTemplates: true },
    branchMode: "static",
    branchPrefix: "t3",
    branchInstructions: "",
    autoPull: false,
    removeAgentCredits: false,
  });
  const change = {
    titleInstructions: "At most four words",
    commitModel: { account: "turns_b", model: "small" },
    commitStyle: { mode: "custom", instructions: "Start with the ticket", useTemplates: false },
    branchPrefix: "me",
    autoPull: true,
    removeAgentCredits: true,
  } as const;
  assert.deepEqual(await textGeneration.changeRules(change), { ...first, ...change });
  await assert.rejects(textGeneration.changeRules({ branchMode: "other" as never }), { code: "invalid" });
  await assert.rejects(textGeneration.changeRules({ doneAfterDays: 3 } as never), { code: "invalid" });
  assert.deepEqual(await textGeneration.rules(), { ...first, ...change });
  assert.equal((await textGeneration.changeRules({ commitModel: null })).commitModel, null);
});

test("an own model API writes a title, keeps its key inside, and does not send it to a new address", async () => {
  const { textGeneration, threads } = run.chat;
  const [api, other] = [await startTextApi("fake-key"), await startTextApi("other-key")];
  try {
    const wanted = { name: "My API", kind: "openaiCompatible", url: api.url } as const;
    await assert.rejects(textGeneration.saveGenerator({ ...wanted, key: "wrong" }), { code: "refused" });
    await assert.rejects(textGeneration.saveGenerator({ ...wanted, url: "file:///etc" }), { code: "invalid" });
    assert.deepEqual(await textGeneration.generators(), []);

    const [saved] = await textGeneration.saveGenerator({ ...wanted, key: "fake-key" });
    assert.ok(saved);
    assert.deepEqual({ ...saved, id: "", models: saved.models.map(({ id }) => id).sort() }, { id: "", name: "My API", kind: "openaiCompatible", url: api.url, hasKey: true, enabled: true, models: ["big-writer", "tiny-writer"], failed: false });
    assert.ok(!JSON.stringify(saved).includes("fake-key"));
    assert.ok(["big-writer", "tiny-writer"].includes(await textGeneration.testGenerator(saved.id)));

    const chat = await run.open("by-api");
    await chat.send("[[say:hello]]");
    await chat.ends(1);
    await textGeneration.set({ account: saved.id, model: "tiny-writer" });
    assert.equal(await threads.regenerateTitle("by-api"), "Title by my own API");

    // The old key stays with the old address, so the new address sees a call without it.
    const refused = other.refused();
    await assert.rejects(textGeneration.saveGenerator({ ...wanted, id: saved.id, url: other.url }), { code: "refused" });
    assert.ok(other.refused() > refused);
    assert.equal((await textGeneration.saveGenerator({ ...wanted, id: saved.id, name: "Renamed" }))[0]?.name, "Renamed");

    assert.deepEqual((await textGeneration.setGeneratorEnabled(saved.id, false)).map(({ enabled, models, hasKey }) => ({ enabled, models, hasKey })), [{ enabled: false, models: [], hasKey: true }]);
    await textGeneration.setGeneratorEnabled(saved.id, true);
    await api.stop();
    assert.deepEqual(await textGeneration.removeGenerator(saved.id), []);
    await assert.rejects(textGeneration.removeGenerator(saved.id), { code: "not_found" });
  } finally {
    await Promise.all([api.stop(), other.stop()]);
    await textGeneration.set({ account: "turns_a", model: "small" });
  }
});
