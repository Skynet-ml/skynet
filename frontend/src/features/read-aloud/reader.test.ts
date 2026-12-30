import assert from "node:assert/strict";
import { test } from "node:test";
import { createReader, READ_ALOUD_DEFAULTS, speechPieces, spokenText } from "./reader.ts";

class Utterance {
  text: string;
  voice: { voiceURI: string } | null = null;
  lang = "";
  rate = 1;
  onstart = () => {};
  onend = () => {};
  onerror = () => {};
  constructor(text: string) {
    this.text = text;
  }
}
Object.assign(globalThis, { SpeechSynthesisUtterance: Utterance });

const voice = (voiceURI: string, lang: string, localService = true) => ({
  voiceURI, name: voiceURI, lang, localService, default: false,
});

function setup(voices: ReturnType<typeof voice>[]) {
  const spoken: Utterance[] = [];
  const calls: string[] = [];
  const synth = {
    getVoices: () => voices,
    speak: (utterance: Utterance) => spoken.push(utterance),
    cancel: () => calls.push("cancel"),
    pause: () => calls.push("pause"),
    resume: () => calls.push("resume"),
  };
  let errors = 0;
  const reader = createReader(
    () => synth as unknown as SpeechSynthesis,
    () => (errors += 1),
  );
  return { reader, spoken, calls, errors: () => errors };
}

const on = { ...READ_ALOUD_DEFAULTS, enabled: true };

test("Markdown marks go away, and code stays only when it is wanted", () => {
  const reply = "# Fix\n\nSee **the** [docs](https://a.test).\n\n```js\nrun();\n```\n\n- `x` is 2 * 3";
  assert.equal(spokenText(reply, true), "Fix\nSee the docs.\nx is 2 * 3");
  assert.match(spokenText(reply, false), /run\(\);/);
  assert.equal(spokenText("Before\n```js\nstill open", true), "Before");
});

test("pieces are short and lose no word", () => {
  const long = Array.from({ length: 200 }, (_, n) => `word${n}`).join(" ");
  const pieces = speechPieces(`One. Two!\n${long}`);
  assert.ok(pieces.every((piece) => piece.length <= 301));
  assert.equal(pieces.join(" "), `One. Two! ${long}`);
});

test("a reply plays piece by piece, pauses, resumes and ends", async () => {
  const { reader, spoken, calls } = setup([voice("en", "en-US")]);
  await reader.start("a", "One. Two.", on);
  assert.equal(reader.reading().state, "loading");
  spoken[0]!.onstart();
  reader.pause();
  assert.deepEqual([reader.reading().state, calls.at(-1)], ["paused", "pause"]);
  reader.resume();
  spoken[0]!.onend();
  assert.equal(spoken[1]!.text, "Two.");
  spoken[1]!.onend();
  assert.equal(reader.reading().state, "idle");
});

test("a remote voice never gets the text", async () => {
  const { reader, spoken, errors } = setup([voice("cloud", "en-US", false)]);
  await reader.start("a", "Private.", { ...on, voice: "cloud" });
  assert.deepEqual([spoken.length, errors(), reader.reading().state], [0, 1, "idle"]);
});

test("Hebrew takes a Hebrew voice", async () => {
  const { reader, spoken } = setup([voice("en", "en-US"), voice("he", "he-IL")]);
  await reader.start("a", "שלום", on);
  assert.equal(spoken[0]!.voice!.voiceURI, "he");
});

test("a new speed repeats the piece, and old events change nothing", async () => {
  const { reader, spoken, errors } = setup([voice("en", "en-US")]);
  await reader.start("a", "One. Two.", on);
  spoken[0]!.onstart();
  reader.setSpeed(1.5);
  spoken[0]!.onerror();
  spoken[0]!.onend();
  assert.deepEqual(spoken.map(({ text, rate }) => [text, rate]), [["One.", 1], ["One.", 1.5]]);
  await reader.start("b", "Three.", on);
  spoken[1]!.onend();
  assert.deepEqual([reader.reading().id, spoken.length, errors()], ["b", 3, 0]);
});

test("a voice that fails stops the reading and reports it once", async () => {
  const { reader, spoken, errors } = setup([voice("en", "en-US")]);
  await reader.start("a", "One.", on);
  spoken[0]!.onerror();
  assert.deepEqual([reader.reading().state, errors()], ["idle", 1]);
});
