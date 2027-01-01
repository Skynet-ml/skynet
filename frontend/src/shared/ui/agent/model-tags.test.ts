import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/model-efforts") {
      const words = `{ low: "Low", high: "High", xhigh: "Extra high" }`;
      const source = `export const effortLabel = (level) => (${words})[level] ?? level;`;
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(source)}` };
    }
    if (specifier === "@/shared/lib/generated/effort-words")
      return {
        shortCircuit: true,
        url: new URL("../../lib/generated/effort-words.ts", import.meta.url).href,
      };
    if (specifier === "@/shared/lib/messages")
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent('export const msg = () => "Effort";')}`,
      };
    return nextResolve(specifier, context);
  },
});

const {
  markTags,
  modelTagCards,
  modelTagKey,
  modelTokenText,
  modelTokens,
  placedTags,
  sameTags,
  shiftTags,
  tagRecords,
  moveTags,
  restoreTags,
  withoutTagMarks,
} = await import("./model-tags.ts");

const OPUS = {
  value: "claude-code/opus",
  name: "Opus 5.5",
  label: "Opus 5.5 · Claude Code",
  efforts: ["low", "high", "xhigh"],
};
const COPILOT = { value: "copilot/opus", name: "Opus 5.5", label: "Opus 5.5 · GitHub Copilot" };
const GPT = { value: "codex-cli/gpt", name: "GPT-6", label: "GPT-6 · Codex", efforts: ["high"] };
const MINI = { value: "codex-cli/mini", name: "GPT-6 mini", label: "GPT-6 mini · Codex" };
const MODELS = [OPUS, GPT, MINI];
const tagOf = (m: { value: string; label: string }, effort?: string) =>
  effort ? { value: m.value, label: m.label, effort } : { value: m.value, label: m.label };

const typed = (text: string, models: Parameters<typeof modelTokens>[1]) =>
  modelTokens(text, models).map(({ tag }) => tag);

test("a tag is @name, and a no-break space joins its effort", () => {
  assert.equal(modelTokenText(OPUS, MODELS), "@Opus 5.5");
  assert.equal(modelTokenText(OPUS, MODELS, "xhigh"), "@Opus 5.5\u00a0Extra\u00a0high");
  const text = `ask ${modelTokenText(OPUS, MODELS, "xhigh")} now`;
  const [token] = modelTokens(text, MODELS);
  assert.deepEqual(token, { start: 4, nameEnd: 13, end: 24, tag: tagOf(OPUS, "xhigh") });
});

test("two models with one name are tagged by their labels", () => {
  const both = [OPUS, COPILOT];
  const text = `${modelTokenText(COPILOT, both)} and ${modelTokenText(OPUS, both, "low")}`;
  assert.equal(text, "@Opus 5.5 · GitHub Copilot and @Opus 5.5 · Claude Code\u00a0Low");
  assert.deepEqual(typed(text, both), [tagOf(COPILOT), tagOf(OPUS, "low")]);
});

test("the longest name wins, and a part of a word is no tag", () => {
  assert.deepEqual(typed("@GPT-6 mini, @gpt-6: go", MODELS), [tagOf(MINI), tagOf(GPT)]);
  assert.deepEqual(typed("@GPT-6.1 a@GPT-6 @GPT-6x GPT-6", MODELS), []);
  assert.deepEqual(typed("@GPT-6@example.com @GPT-6@file.ts @GPT-6+x@example.com", MODELS), []);
  assert.deepEqual(typed("@GPT-6/@GPT-6 mini", MODELS), [tagOf(GPT)]);
  assert.deepEqual(typed("Done with @GPT-6.", MODELS), [tagOf(GPT)]);
});

test("a normal space joins no effort, and a name with an unknown word is no tag", () => {
  assert.deepEqual(typed("@Opus 5.5 High", MODELS), [tagOf(OPUS)]);
  assert.deepEqual(typed("@Opus 5.5\u00a0Huge", MODELS), []);
  // A level that this model does not have, and a model with no levels.
  assert.deepEqual(typed("@GPT-6\u00a0Low", MODELS), []);
  assert.deepEqual(typed("@GPT-6 mini\u00a0Low", MODELS), []);
  // French puts this space before some marks.
  assert.deepEqual(typed("@Opus 5.5\u00a0: go", MODELS), [tagOf(OPUS)]);
  assert.deepEqual(typed("@Opus 5.5\u00a0high!", MODELS), [tagOf(OPUS, "high")]);
});

test("the records list each model and effort once, with all its places", () => {
  const text = "@Opus 5.5\u00a0High @Opus 5.5\u00a0High @Opus 5.5\u00a0Low";
  const records = tagRecords(modelTokens(text, MODELS));
  assert.deepEqual(records, [
    { ...tagOf(OPUS, "high"), at: [[0, 14], [15, 29]] },
    { ...tagOf(OPUS, "low"), at: [[30, 43]] },
  ]);
  assert.deepEqual(
    placedTags(text, records).map(({ start, nameEnd, end }) => [start, nameEnd, end]),
    [[0, 9, 14], [15, 24, 29], [30, 39, 43]],
  );
});

test("a text has only its recorded tags, and only where their text still stands", () => {
  const text = "@Opus 5.5 or @Opus 5.5 or @Opus 5\\.5";
  const at = (...places: Array<[number, number]>) => [{ ...tagOf(OPUS), at: places }];
  const starts = (tags: ReturnType<typeof at> | undefined) =>
    placedTags(text, tags).map(({ start }) => start);
  assert.deepEqual(starts(undefined), []);
  assert.deepEqual(starts([tagOf(OPUS)] as never), [], "a stored tag from before the places");
  assert.deepEqual(starts(at([13, 22])), [13]);
  assert.deepEqual(starts(at([26, 36])), [26], "Markdown escaped the name");
  assert.deepEqual(starts(at([12, 21], [0, 5], [30, 90])), [], "a place that holds other text");
  assert.deepEqual(placedTags(text, [{ ...tagOf(OPUS, "high"), at: [[0, 9]] }]), []);
});

test("the records move with a part of the text", () => {
  const whole = "  ask @GPT-6 ";
  const tags = [{ ...tagOf(GPT), at: [[6, 12]] as const }];
  const part = moveTags(whole, tags, (text) => text.trim());
  assert.deepEqual(part, [{ ...tagOf(GPT), at: [[4, 10]] }]);
  assert.deepEqual(shiftTags(part, 2), tags);
  assert.deepEqual(restoreTags(whole, part, (text) => text.trim()), tags);
  assert.deepEqual(moveTags(whole, tags, () => "ask"), []);
  assert.equal(sameTags(tags, shiftTags(tags, 0)), true);
  assert.equal(sameTags(tags, part), false);
});

test("the marks for a Markdown parser stand only in recorded tags and go away again", () => {
  const text = "@GPT-6 and @GPT-6";
  const { source, places } = markTags(text, [{ ...tagOf(GPT), at: [[11, 17]] }]);
  assert.equal(source.startsWith("@GPT-6 and @"), true);
  assert.equal(places.length, 1);
  assert.equal(withoutTagMarks(source), text);
  assert.equal(markTags(text, undefined).source, text);
});

test("an effort word of any app language names its level", () => {
  const both = "@Opus 5.5\u00a0נמוכה @Opus 5.5\u00a0גבוהה @Opus 5.5\u00a0גבוהה\u00a0במיוחד";
  assert.deepEqual(typed(both, MODELS), [
    tagOf(OPUS, "low"),
    tagOf(OPUS, "high"),
    tagOf(OPUS, "xhigh"),
  ]);
  assert.deepEqual(typed("@Opus 5.5\u00a0عالٍ\u00a0جدًا", MODELS), [tagOf(OPUS, "xhigh")]);
});

test("a name that two hosts have tags nothing without its host", () => {
  assert.deepEqual(typed("@Opus 5.5\u00a0High", [COPILOT, OPUS]), []);
});

test("a name with a host that left the list does not go to another host", () => {
  assert.deepEqual(typed("@Opus 5.5 · Claude Code\u00a0High", [COPILOT]), []);
});

test("text after a tag is plain, unless it is the source of a host", () => {
  assert.deepEqual(typed("@Opus 5.5 · review", [OPUS]), [tagOf(OPUS)]);
  assert.deepEqual(typed("@Opus 5.5 · GitHub Copilot", [OPUS]), []);
});

test("a letter that grows in lower case does not move a tag", () => {
  assert.deepEqual(typed("İncele @Opus 5.5\u00a0High", MODELS), [tagOf(OPUS, "high")]);
});

test("a hover card names the source and the effort, and each effort has its own card", () => {
  const tags = [tagOf(OPUS, "high"), tagOf(OPUS)];
  assert.deepEqual(modelTagCards(tags), [
    { name: "model:claude-code/opus:high", description: "Opus 5.5 · Claude Code · Effort: High" },
    { name: "model:claude-code/opus:", description: "Opus 5.5 · Claude Code" },
  ]);
  assert.notEqual(modelTagKey(tags[0]!), modelTagKey(tags[1]!));
});

test("a tag after a direction mark is a tag", () => {
  assert.deepEqual(typed("\u05e9\u05dc\u05d5\u05dd \u200e@GPT-6 mini", MODELS), [tagOf(MINI)]);
});
