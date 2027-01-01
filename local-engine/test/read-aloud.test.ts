/** Voices with a real T3. The companies are a fake server on this computer, and no model is downloaded. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import type { Sidecar } from "../src/index.ts";
import { createReadAloud } from "../src/read-aloud.ts";
import { createSpeech } from "../src/speech.ts";
import type { ReadAloudApi } from "../src/types.ts";
import { startVoices } from "../fake/voices.ts";
import { startSpeechSidecar } from "./harness.ts";

const KEY = "made-up-key-2";
let voices: Awaited<ReturnType<typeof startVoices>>;
let sidecar: Sidecar;
let connection: T3Connection;
let aloud: ReadAloudApi;
before(async () => {
  voices = await startVoices(KEY);
  sidecar = await startSpeechSidecar(voices.url);
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  aloud = createReadAloud({ connection } as Context);
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
  await voices?.stop();
});

const input = { source: "xai" as const, text: "Hello there, world.", model: "grok-tts", voice: "eve", speed: 1.2, language: "en" };

test("without a key a company has no voices and reads nothing", async () => {
  assert.equal((await aloud.voices("xai")).models.flatMap((model) => model.voices).length, 0);
  await assert.rejects(aloud.start(input), { code: "refused", reason: "missing-key" });
  await assert.rejects(async () => aloud.voices("openai" as never), { code: "invalid" });
});

test("a company reads a text: sound in parts and the times of the words", async () => {
  await createSpeech({ connection } as Context).saveKey("xai", KEY);
  const { models } = await aloud.voices("xai");
  assert.deepEqual(models[0]!.voices, [{ id: "eve", name: "eve" }]);
  assert.equal(models[0]!.setsSpeed, true);
  const { id } = await aloud.start(input);
  const parts: Buffer[] = [];
  for (let done = false; !done; ) {
    const part = await aloud.audio(id);
    parts.push(Buffer.from(part.base64, "base64"));
    done = part.done;
  }
  const sound = Buffer.concat(parts);
  assert.ok(sound.byteLength > 1000);
  assert.ok(sound.subarray(0, 3).toString("latin1") === "ID3" || sound[0] === 0xff);
  const asked = JSON.parse(voices.asked.find(({ path }) => path === "/api.x.ai/v1/tts")!.body);
  assert.deepEqual([asked.text, asked.voice_id, asked.speed], [input.text, "eve", 1.2]);
  let times = await aloud.timings({ id, after: 0 });
  while (!times.done) times = await aloud.timings({ id, after: 0 });
  assert.ok(times.seconds! > 0.5);
  await assert.rejects(aloud.audio(id), { code: "not_found" });
});

test("the engine says formulas, and names the TeX that it cannot read", async () => {
  const { words } = await aloud.math({ formulas: [{ tex: "\\frac{a}{b}", display: true }, { tex: "\\frac{", display: false }], language: "en" });
  assert.match(words[0]!, /a over b|StartFraction|fraction/i);
  assert.equal(words[1], null);
  await assert.rejects(async () => aloud.math({ formulas: [{ tex: 1 } as never], language: "en" }), { code: "invalid" });
});

test("a stopped reading gives no more sound", async () => {
  const { id } = await aloud.start({ ...input, text: "Another text." });
  await aloud.stop(id);
  await assert.rejects(aloud.audio(id), { code: "not_found" });
  await assert.rejects(aloud.start({ ...input, speed: 3 }), { code: "invalid" });
  await assert.rejects(aloud.start({ ...input, text: " " }), { code: "invalid" });
});

test("the voices of this computer wait for a click, and so does the model for the times of the words", async () => {
  const before = voices.asked.length;
  const first = await aloud.voices("engine");
  assert.equal(voices.asked.length, before);
  assert.equal(first.exactWords, false);
  assert.equal(first.wordTiming?.state, "downloadable");
  assert.ok(first.wordTiming!.size > 0);
  const model = first.models.find(({ download }) => download?.state === "downloadable")!;
  await aloud.downloadModel(model.id);
  for (let turn = 0; ; turn++) {
    const now = (await aloud.voices("engine")).models.find(({ id }) => id === model.id)!.download!;
    if (now.failed) break;
    assert.ok(turn < 100, now.state);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.equal((await aloud.cancelDownload(model.id)).models.find(({ id }) => id === model.id)!.download!.failed, false);
  await assert.rejects(aloud.linkModels("/no/such/folder"), { name: "LocalChatError" });
  assert.equal((await aloud.removeModel(model.id)).models.find(({ id }) => id === model.id)!.download!.state, "downloadable");
  const asked = voices.asked.length;
  await aloud.prepare(model.id);
  assert.equal(voices.asked.length, asked, "a voice that is not here does not download by itself");
  await assert.rejects(async () => aloud.prepare(""), { code: "invalid" });
});
