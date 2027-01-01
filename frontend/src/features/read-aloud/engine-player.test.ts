import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createEngineReader, estimateWords, NoVoiceError, partFrom } from "./engine-player.ts";
import { chosenVoice } from "./engine-voices.ts";
import { loadReadAloudSettings, READ_ALOUD_DEFAULTS, speechPieces } from "./reader.ts";

const model = (id: string, voices = ["a", "b"], state?: string) => ({
  id, name: id, languages: [], recommended: false, setsSpeed: false,
  voices: voices.map((voice) => ({ id: voice, name: voice })),
  download: state ? { state, size: 1, downloaded: null, linkedFrom: null, failed: false } : null,
});
const catalog = (...models: ReturnType<typeof model>[]) =>
  ({ defaultModel: "two", choosesModel: true, failed: false, exactWords: false, wordTiming: null, models }) as never;
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));

class Sound {
  log: string[] = [];
  bytes: number[] = [];
  at = 0;
  buffered = 1000;
  playRate = 0;
  whenEnded = () => {};
  finished = new Promise<void>((resolve) => (this.whenEnded = resolve));
  push = (bytes: Uint8Array) => void this.bytes.push(...bytes);
  end = () => void this.log.push("end");
  play = async () => void this.log.push("play");
  pause = () => void this.log.push("pause");
  rate = (rate: number) => void (this.playRate = rate);
  seconds = () => this.at;
  seek = (seconds: number) => {
    if (seconds > this.buffered) return false;
    this.log.push(`seek ${seconds}`);
    return true;
  };
  close = () => {
    this.log.push("close");
    this.whenEnded();
  };
}

const on = { ...READ_ALOUD_DEFAULTS, enabled: true, source: "xai" as const };
type Timings = { words: object[]; done: boolean; seconds: number | null };
function setup(more: object = {}, timings: Timings = { words: [], done: true, seconds: 10 }) {
  const starts: Array<Record<string, unknown>> = [];
  const stopped: string[] = [];
  const sounds: Sound[] = [];
  const errors: unknown[] = [];
  const calls = {
    voices: async () => catalog(model("one"), model("two")),
    start: async (input: Record<string, unknown>) => {
      starts.push(input);
      return { id: `r${starts.length}` };
    },
    audio: async () => ({ base64: btoa("ab"), done: true }),
    timings: async () => timings,
    stop: async (id: string) => void stopped.push(id),
    ...more,
  };
  const reader = createEngineReader(
    calls as never,
    () => {
      const sound = new Sound();
      sounds.push(sound);
      return sound as never;
    },
    () => {},
    (error) => errors.push(error),
  );
  return { reader, starts, stopped, sounds, errors };
}

test("a company's voice gets the engine's words for a formula", async () => {
  const { reader, starts } = setup({ math: async () => ["x squared by the engine"] });
  await reader.start("a", "So \\(x^2\\)", on);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(starts[0]!.text, "So x squared by the engine");
  reader.stop();
});

const exact: Timings = {
  words: [
    { start: 0, end: 3, startSeconds: 0, endSeconds: 1 },
    { start: 4, end: 8, startSeconds: 1, endSeconds: 2 },
    { start: 9, end: 14, startSeconds: 2, endSeconds: 3 },
  ],
  done: true,
  seconds: 3,
};

let saved = "{}";
beforeEach(() => {
  saved = "{}";
  Object.assign(globalThis, { localStorage: { getItem: () => saved } });
});

test("the Mac stays the default, and a broken choice falls back to it", () => {
  assert.equal(loadReadAloudSettings().source, "");
  saved = JSON.stringify({ source: "other", voices: { xai: { model: 3, voice: "a" }, bad: {} } });
  const { source, voices } = loadReadAloudSettings();
  assert.equal(source, "");
  assert.deepEqual(voices, { xai: { model: null, voice: "a" } });
});

test("the pick reads while it is there; a model without its files never reads", () => {
  assert.equal(chosenVoice(catalog(model("one"), model("two")), undefined)?.model.id, "two");
  const pick = chosenVoice(catalog(model("one"), model("two")), { model: "one", voice: "b" });
  assert.deepEqual([pick?.model.id, pick?.voice], ["one", "b"]);
  assert.equal(chosenVoice(catalog(model("one")), { model: "gone", voice: "gone" })?.voice, "a");
  assert.equal(chosenVoice(catalog(model("two", ["a"], "downloadable")), undefined), null);
});

test("a long reply goes out in parts that lose no word", () => {
  const pieces = speechPieces("Word after word here. ".repeat(500));
  const texts: string[] = [];
  for (let piece = 0; piece < pieces.length; ) {
    const part = partFrom(pieces, piece, 0);
    assert.ok(part.text.length <= 4000);
    texts.push(part.text);
    piece = part.pieces.at(-1)!.piece + 1;
  }
  assert.ok(texts.length > 1);
  assert.equal(texts.join(" "), pieces.join(" "));
});

test("the estimate fills the sound and gives a full stop more time", () => {
  const [one, two] = estimateWords("same. same", 14);
  assert.equal(one!.startSeconds, 0);
  assert.equal(two!.endSeconds, 14);
  assert.ok(one!.endSeconds > 7);
});

test("a reply plays its sound to the end and frees the engine", async () => {
  const { reader, starts, stopped, sounds, errors } = setup();
  await reader.start("m", "One two three.", { ...on, speed: 1.25 });
  await settle();
  assert.equal(reader.reading().state, "playing");
  assert.deepEqual(starts[0], { source: "xai", text: "One two three.", model: "two", voice: "a", speed: 1.25, language: "en" });
  assert.deepEqual(sounds[0]!.bytes, [97, 98]);
  // This voice has one speed, so the player makes it faster.
  assert.equal(sounds[0]!.playRate, 1.25);
  sounds[0]!.whenEnded();
  await settle();
  assert.equal(reader.reading().state, "idle");
  assert.deepEqual(stopped, ["r1"]);
  assert.deepEqual(errors, []);
});

test("the next part starts after the one before it, and a pause between them holds", async () => {
  const { reader, starts, sounds } = setup();
  await reader.start("m", "Word after word here. ".repeat(250), on);
  await settle();
  assert.equal(starts.length, 1);
  reader.pause();
  sounds[0]!.whenEnded();
  await settle();
  assert.equal(starts.length, 2);
  assert.ok(!sounds[1]!.log.includes("play"));
  reader.resume();
  await settle();
  assert.ok(sounds[1]!.log.includes("play"));
  reader.stop();
});

test("the mark follows the words of the sound", async () => {
  const { reader, sounds } = setup({}, exact);
  await reader.start("m", "One\ntwo2 three", on);
  sounds[0]!.at = 2.1;
  await settle(80);
  assert.deepEqual([reader.place().piece, reader.place().char], [1, 5]);
  reader.stop();
  assert.equal(reader.place().char, null);
});

test("a click moves inside the sound when the times are exact, and reads again when they are not", async () => {
  const first = setup({}, exact);
  await first.reader.start("m", "One\ntwo2 three", on);
  await settle();
  first.reader.pause();
  first.reader.seek(1, 5);
  assert.ok(first.sounds[0]!.log.includes("seek 2"));
  assert.equal(first.reader.reading().state, "playing");
  assert.equal(first.starts.length, 1);
  first.sounds[0]!.buffered = 1;
  first.reader.seek(1, 5);
  await settle();
  assert.equal(first.starts[1]!.text, "three");
  first.reader.stop();

  const second = setup();
  await second.reader.start("m", "One\ntwo2 three", on);
  await settle();
  second.reader.seek(1, 0);
  await settle();
  assert.equal(second.starts[1]!.text, "two2 three");
  assert.ok(second.sounds[0]!.log.includes("close"));
  assert.deepEqual(second.stopped, ["r1"]);
  second.reader.stop();
});

test("a late answer of an older reply frees its sound and does not play", async () => {
  const open: Array<(answer: { id: string }) => void> = [];
  const { reader, stopped, sounds, errors } = setup({
    start: () => new Promise((resolve) => open.push(resolve)),
  });
  await reader.start("old", "Old reply.", on);
  await reader.start("new", "New reply.", on);
  open[1]!({ id: "new" });
  await settle();
  open[0]!({ id: "old" });
  await settle();
  assert.equal(sounds.length, 1);
  assert.deepEqual(stopped, ["old"]);
  assert.equal(reader.reading().id, "new");
  assert.deepEqual(errors, []);
  reader.stop();
});

test("a refused reply, a sound that breaks and no voice end the reading and say so once", async () => {
  const refused = new Error("refused");
  for (const more of [
    { start: async () => Promise.reject(refused) },
    { audio: async () => Promise.reject(refused) },
    { voices: async () => Promise.reject(refused) },
  ]) {
    const { reader, errors } = setup(more);
    await reader.start("m", "One.", on);
    await settle();
    assert.equal(reader.reading().state, "idle");
    assert.deepEqual(errors, [refused]);
  }
  const { reader, errors } = setup({ voices: async () => catalog() });
  await reader.start("m", "One.", on);
  assert.ok(errors[0] instanceof NoVoiceError);
});

test("without word times the sound still plays", async () => {
  const { reader, errors } = setup({ timings: async () => Promise.reject(new Error("none")) });
  await reader.start("m", "One.", on);
  await settle();
  assert.equal(reader.reading().state, "playing");
  assert.deepEqual(errors, []);
  reader.stop();
});
