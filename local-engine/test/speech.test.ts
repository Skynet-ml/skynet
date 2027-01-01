/** Speech to text with a real T3. The companies are a fake server on this computer, and no model is downloaded. */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import type { Sidecar } from "../src/index.ts";
import { createSpeech } from "../src/speech.ts";
import { WebSocketServer } from "../src/t3.ts";
import type { SpeechApi, SpeechEngine } from "../src/types.ts";
import { createVoiceWords } from "../src/voice-words.ts";
import { startVoices } from "../fake/voices.ts";
import { FAKE_ACCOUNT, startSpeechSidecar } from "./harness.ts";

const KEY = "made-up-key-1";
const options = { language: "auto", removeHesitation: true, skipSilence: true, toEnglish: false, correctionWord: "" };
const second = new Uint8Array(Int16Array.from({ length: 16_000 }, (_, at) => Math.sin(at / 15) * 9000).buffer);

let voices: Awaited<ReturnType<typeof startVoices>>;
let sidecar: Sidecar;
let connection: T3Connection;
let speech: SpeechApi;
before(async () => {
  voices = await startVoices(KEY);
  sidecar = await startSpeechSidecar(voices.url);
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  speech = createSpeech({ connection } as Context);
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
  await voices?.stop();
});

test("a key goes in, never comes back, and goes away again", async () => {
  assert.deepEqual(await speech.keys(), { openai: false, xai: false, openrouter: false, elevenlabs: false });
  await speech.saveKey("openai", ` ${KEY} `);
  await speech.saveKey("elevenlabs", KEY);
  assert.deepEqual(await speech.keys(), { openai: true, xai: false, openrouter: false, elevenlabs: true });
  await speech.removeKey("elevenlabs");
  assert.equal((await speech.keys()).elevenlabs, false);
  await assert.rejects(async () => speech.saveKey("openai", "two words"), (error: Error) => !error.message.includes("two words"));
  await assert.rejects(async () => speech.saveKey("other" as never, KEY), { code: "invalid" });
});

test("a company gets the recording and the words of dictation", async () => {
  await createVoiceWords({ connection } as Context).save([{ term: "Supabase", aliases: [] }]);
  voices.asked.length = 0;
  assert.deepEqual(await speech.transcribe({ by: "openai", options, data: second }), { text: "hello from the cloud" });
  assert.deepEqual(voices.asked.map(({ path }) => path), ["/api.openai.com/v1/audio/transcriptions"]);
  assert.match(voices.asked[0]!.body, /Supabase/);
});

test("a refusal gives its reason and nothing of the company's text", async () => {
  await assert.rejects(speech.transcribe({ by: "xai", options, data: second }), { code: "refused", reason: "missing-key" });
  voices.refuseWith(429);
  await assert.rejects(speech.transcribe({ by: "openai", options, data: second }), (error: Error & { reason?: string }) => error.reason === "rate-limit" && !JSON.stringify([error.message, error.cause]).includes(KEY));
  voices.refuseWith(200);
  await assert.rejects(speech.transcribe({ by: "openai", options, data: new Uint8Array() }), { code: "invalid" });
  await assert.rejects(speech.transcribe({ by: "openai", options: { ...options, skipSilence: "no" as never }, data: second }), { code: "invalid" });
});

test("OpenRouter's sign-in with the code that it shows", async () => {
  const { url, state } = await speech.startSignIn(true);
  assert.equal(new URL(url).searchParams.get("callback_url"), null);
  assert.equal(new URL(url).origin, "https://openrouter.ai");
  await speech.finishSignIn({ state, code: " made-up-code " });
  assert.equal((await speech.keys()).openrouter, true);
  await assert.rejects(speech.finishSignIn({ state, code: "made-up-code" }), { code: "refused", reason: "expired" });
  assert.deepEqual(await speech.openRouterModels(), [{ id: "maker/listen-1", name: "Listen 1" }]);
  voices.asked.length = 0;
  await speech.transcribe({ by: "openrouter", model: "maker/listen-1", options, data: second });
  assert.match(voices.asked[0]!.body, /maker\/listen-1/);
});

test("OpenRouter's sign-in comes back to the engine by itself", async () => {
  await speech.removeKey("openrouter");
  const { url, state } = await speech.startSignIn();
  const back = new URL(new URL(url).searchParams.get("callback_url")!);
  assert.equal(back.hostname, "localhost");
  assert.equal(await speech.signInStatus(state), "pending");
  back.searchParams.set("state", state);
  back.searchParams.set("code", "made-up-code");
  assert.equal((await fetch(back)).status, 200);
  assert.equal(await speech.signInStatus(state), "signed-in");
  assert.equal((await speech.keys()).openrouter, true);
  assert.equal(await speech.signInStatus("made-up-state"), "expired");
});

type Ready = Extract<SpeechEngine, { kind: "ready" }>;
const ready = (engine: SpeechEngine): Ready => {
  assert.equal(engine.kind, "ready");
  return engine as Ready;
};

test("the engine's own models: nothing loads by itself, and a failed download says so", async () => {
  const first = ready(await speech.engine());
  assert.ok(first.models.length > 0);
  assert.ok(first.models.every(({ state, size, failed }) => state === "downloadable" && size > 0 && !failed));
  const model = first.models[0]!.id;
  assert.equal(ready(await speech.downloadModel(model)).models[0]!.id, model);
  for (let turn = 0; ; turn++) {
    const now = ready(await speech.engine()).models[0]!;
    if (now.failed) break;
    assert.ok(turn < 100, now.state);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.ok(voices.asked.some(({ path }) => path.startsWith("/huggingface.co/")));
  assert.equal(ready(await speech.cancelDownload(model)).models[0]!.failed, false);
  await assert.rejects(speech.linkModels("/no/such/file.gguf"), { name: "LocalChatError" });
  await assert.rejects(speech.transcribe({ by: "engine", options, data: second }), { code: "refused" });
});

test("a model that is not on this computer cannot be used; to remove it or to empty the memory changes nothing", async () => {
  const before = ready(await speech.engine());
  const model = before.models[0]!.id;
  await assert.rejects(speech.useModel(model), { code: "refused" });
  await assert.rejects(speech.useModel("no-such-model"), { code: "refused" });
  await assert.rejects(async () => speech.removeModel(" "), { code: "invalid" });
  assert.deepEqual(await speech.removeModel(model), before);
  await assert.rejects(speech.prepare(), { code: "refused" });
  await speech.unload();
});

test("acceleration and the time in memory", async () => {
  assert.equal(ready(await speech.setAcceleration("cpu")).acceleration, "cpu");
  assert.equal(ready(await speech.setKeepLoaded("min_5")).keepLoaded, "min_5");
  await assert.rejects(async () => speech.setAcceleration("fast"), { code: "invalid" });
  await assert.rejects(async () => speech.setKeepLoaded("min_3" as never), { code: "invalid" });
});

test("the model that cleans up", async () => {
  assert.deepEqual(await speech.cleanUpModel(), { model: null });
  const model = { account: FAKE_ACCOUNT, model: "default" };
  await speech.setCleanUpModel(model);
  assert.deepEqual(await speech.cleanUpModel(), { model });
  await speech.setCleanUpModel();
  assert.deepEqual(await speech.cleanUpModel(), { model: null });
  await assert.rejects(speech.cleanUp({ text: "", draft: "", at: 0, instructions: "", correctionWord: "" }), { code: "invalid" });
});

/** T3's own engine needs a model for a live take, so the protocol runs against a stand-in for T3. */
async function startLiveFake() {
  const asked: { path: string; body: string }[] = [];
  const server = createServer(async (request, response) => {
    let body = "";
    for await (const part of request) body += part;
    asked.push({ path: request.url ?? "", body });
    if (request.url?.startsWith("/api/auth/")) return void response.end(JSON.stringify({ ticket: "made-up-ticket" }));
    if (request.url === "/api/voice/post-process") return void response.end(JSON.stringify({ text: "Clean words." }));
    response.writeHead(400).end(JSON.stringify({ reason: "Secret text of T3" }));
  });
  const sockets = new WebSocketServer({ server });
  let bytes = 0;
  sockets.on("connection", (socket, request) => {
    asked.push({ path: request.url ?? "", body: "" });
    socket.on("message", (data, binary) => {
      if (binary) {
        bytes += (data as Buffer).byteLength;
        return socket.send(JSON.stringify({ type: "update", revision: 1, text: { committed: "one", tentative: ` ${bytes}` } }));
      }
      const command = JSON.parse(String(data)) as { type: string; audioEncoding?: string };
      if (command.type === "start") return socket.send(JSON.stringify(command.audioEncoding === "pcm16" ? { type: "ready" } : { type: "error" }));
      socket.send(JSON.stringify({ type: "finished", text: "one two" }));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const http = { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, authorization: "Bearer made-up" };
  const api = createSpeech({ connection: { http, call: async () => ({ speechProjectCustomWords: [] }) } } as unknown as Context);
  return { api, asked, sockets, stop: () => (sockets.clients.forEach((socket) => socket.terminate()), server.closeAllConnections(), server.close()) };
}

test("words while the user talks", async () => {
  const fake = await startLiveFake();
  try {
    const { id } = await fake.api.startLive(options);
    assert.ok(fake.asked.some(({ path }) => path === "/ws/voice?wsTicket=made-up-ticket"));
    // More than one part of T3's size.
    assert.deepEqual(await fake.api.sendLive({ id, data: new Uint8Array(100_000) }), { committed: "one", tentative: " 100000" });
    assert.deepEqual(await fake.api.finishLive(id), { text: "one two" });
    await assert.rejects(async () => fake.api.sendLive({ id, data: second }), { code: "not_found" });

    const lost = await fake.api.startLive(options);
    fake.sockets.clients.forEach((socket) => socket.terminate());
    await assert.rejects(async () => fake.api.finishLive(lost.id), { name: "LocalChatError" });
    const stopped = await fake.api.startLive(options);
    await fake.api.stopLive(stopped.id);
    await assert.rejects(async () => fake.api.sendLive({ id: stopped.id, data: second }), { name: "LocalChatError" });
  } finally {
    fake.stop();
  }
});

test("the clean-up sends the words and the text of the box, and T3's own texts stay here", async () => {
  const fake = await startLiveFake();
  try {
    assert.deepEqual(await fake.api.cleanUp({ text: "clean words", draft: "Hi ", at: 9, instructions: "", correctionWord: "sorry" }), { text: "Clean words." });
    const sent = JSON.parse(fake.asked.find(({ path }) => path === "/api/voice/post-process")!.body);
    assert.deepEqual(sent.draft, { text: "Hi ", selection: { start: 3, end: 3 } });
    assert.deepEqual(sent.options.speechPostProcessingPrompt, { mode: "default", customInstructions: "" });
    await assert.rejects(fake.api.transcribe({ by: "engine", options, data: second }), (error: Error & { reason?: string }) => error.reason === undefined && !error.message.includes("Secret"));
  } finally {
    fake.stop();
  }
});
