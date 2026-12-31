/** The word list of dictation is kept by T3 and comes back from it. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import type { Sidecar } from "../src/index.ts";
import { createVoiceWords } from "../src/voice-words.ts";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let connection: T3Connection;
before(async () => {
  ({ sidecar } = await startTestSidecar());
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
});

test("T3 keeps the word list", async () => {
  const words = createVoiceWords({ connection } as Context);
  assert.deepEqual(await words.list(), []);
  const list = [{ term: "Supabase", aliases: ["super bass"] }, { term: "סקיינט", aliases: [] }];
  assert.deepEqual(await words.save([{ term: " Supabase ", aliases: ["super bass"] }, list[1]!]), list);
  assert.deepEqual(await words.list(), list);
  for (const wrong of [
    [{ term: " ", aliases: [] }],
    [{ term: "a", aliases: ["A"] }],
    [{ term: "x".repeat(51), aliases: [] }],
    [{ term: "a", aliases: [..."bcdefghij"] }],
    Array.from({ length: 101 }, (_, index) => ({ term: `w${index}`, aliases: [] })),
    [{ term: "a" }],
  ]) await assert.rejects(words.save(wrong as never), { code: "invalid" });
  assert.deepEqual(await words.list(), list);
  assert.deepEqual(await words.save([]), []);
});

test("a project keeps its own words, and an empty list gives them back", async () => {
  const run = await startTurnsChat();
  try {
    const { voiceWords } = run.chat;
    const general = [{ term: "Supabase", aliases: [] }];
    const own = [{ term: "Skynet", aliases: ["sky net"] }];
    await voiceWords.save(general);
    assert.deepEqual(await voiceWords.list(run.folder), []);
    assert.deepEqual(await voiceWords.save(own, run.folder), own);
    assert.deepEqual(await voiceWords.list(run.folder), own);
    assert.deepEqual(await voiceWords.list(), general);
    assert.deepEqual(await voiceWords.save([], run.folder), []);
    assert.deepEqual(await voiceWords.list(run.folder), []);
    assert.deepEqual(await voiceWords.list("/no/such/project"), []);
  } finally {
    await run.close();
  }
});
