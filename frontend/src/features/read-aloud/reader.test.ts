import assert from "node:assert/strict";
import { test } from "node:test";
import { matchWords } from "./word-match.ts";
import { createReader, READ_ALOUD_DEFAULTS, speechPieces, spokenReply, spokenText } from "./reader.ts";

class Utterance {
  text: string;
  voice: { voiceURI: string } | null = null;
  lang = "";
  rate = 1;
  onstart = () => {};
  onboundary = (_event: { name: string; charIndex: number }) => {};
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

test("the engine says the formulas; its own table helps only without the engine and in Hebrew", async () => {
  const asked: unknown[] = [];
  const say = async (formulas: Array<{ tex: string }>) => {
    asked.push(formulas);
    return formulas.map(({ tex }) => (tex === "y" ? null : `said ${tex}`));
  };
  const reply = "So \\(x^2\\) and \\(y\\).\n\n$$\nx^2\n$$";
  assert.equal(await spokenReply(reply, true, say), "So said x^2 and y.\nsaid x^2");
  assert.deepEqual(asked, [
    [
      { tex: "x^2", display: true },
      { tex: "x^2", display: false },
      { tex: "y", display: false },
    ],
  ]);
  const own = spokenText(reply, true);
  assert.equal(await spokenReply(reply, true, () => Promise.reject(new Error("off"))), own);
  asked.length = 0;
  assert.equal(await spokenReply("No formula", true, say), "No formula");
  const hebrew = "אז \\(x^2\\)";
  assert.equal(await spokenReply(hebrew, true, say), spokenText(hebrew, true));
  assert.deepEqual(asked, []);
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

test("a formula, a file, an address and keys are said in words", () => {
  const say = (text: string) => spokenText(text, true);
  assert.equal(say("So $$\\frac{a}{b} \\le x^2$$ holds."), "So a over b is at most x squared holds.");
  assert.equal(
    say("\\[\n\\sum_{i=1}^{n} \\sqrt{x_i}\n\\]"),
    "the sum from i equals 1 to n of the square root of x sub i",
  );
  assert.equal(say("```math\n\\alpha \\in \\mathbb{R}\n```"), "alpha in R");
  assert.equal(say("נוסחה: \\(x^2 = 4\\)"), "נוסחה: x בריבוע שווה 4");
  assert.equal(say("It costs $5 or $6."), "It costs $5 or $6.");
  assert.equal(say("See `src/a/run.ts:12-14` and `x/y`."), "See run.ts lines 12 to 14 and x/y.");
  assert.equal(say("Go to https://www.a.test/one/two?x=1."), "Go to a.test.");
  assert.equal(say("Press ⌘⇧K, or a → b"), "Press Command Shift K, or a → b");
});

test("the place follows the voice, and a new speed or a jump starts at the word", async () => {
  const { reader, spoken } = setup([voice("en", "en-US")]);
  await reader.start("a", "One two three. Four five.", on);
  assert.deepEqual(reader.place(), { pieces: ["One two three.", "Four five."], piece: 0, char: null });
  spoken[0]!.onstart();
  spoken[0]!.onboundary({ name: "word", charIndex: 4 });
  assert.equal(reader.place().char, 4);
  reader.setSpeed(1.5);
  assert.equal(spoken[1]!.text, "two three.");
  spoken[0]!.onboundary({ name: "word", charIndex: 0 });
  assert.equal(reader.place().char, 4, "the old piece moves nothing");
  spoken[1]!.onboundary({ name: "word", charIndex: 4 });
  assert.equal(reader.place().char, 8);
  reader.pause();
  reader.seek(1, 5);
  assert.equal(reader.reading().state, "playing");
  assert.equal(spoken.at(-1)!.text, "five.");
  spoken.at(-1)!.onend();
  assert.equal(reader.reading().id, null);
  assert.deepEqual(reader.place().pieces, []);
});

test("spoken words find their shown words around steps and other text", () => {
  const shown = "Read the file The answer is x+y² in the end.".split(" ");
  const said = "The answer is x plus y in the end.".split(" ");
  assert.deepEqual(matchWords(said, shown), [3, 4, 5, null, null, null, 7, 8, 9]);
});
