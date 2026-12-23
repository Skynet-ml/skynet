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
  asPlainText,
  modelTagCards,
  modelTagKey,
  modelTagsIn,
  modelTokenText,
  modelTokens,
  storedModels,
  unclearTagIn,
  withStoredTags,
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
  assert.deepEqual(modelTagsIn(text, both), [tagOf(COPILOT), tagOf(OPUS, "low")]);
});

test("the longest name wins, and a part of a word is no tag", () => {
  assert.deepEqual(modelTagsIn("@GPT-6 mini, @gpt-6: go", MODELS), [tagOf(MINI), tagOf(GPT)]);
  assert.deepEqual(modelTagsIn("@GPT-6.1 a@GPT-6 @GPT-6x GPT-6", MODELS), []);
  assert.deepEqual(modelTagsIn("Done with @GPT-6.", MODELS), [tagOf(GPT)]);
});

test("a normal space joins no effort, and an unknown word makes the tag unclear", () => {
  assert.deepEqual(modelTagsIn("@Opus 5.5 High", MODELS), [tagOf(OPUS)]);
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0Huge", MODELS), []);
  assert.equal(unclearTagIn("ask @Opus 5.5\u00a0Huge", MODELS), "@Opus 5.5\u00a0Huge");
  // A level that this model does not have, and a model with no levels.
  assert.equal(unclearTagIn("@GPT-6\u00a0Low", MODELS), "@GPT-6\u00a0Low");
  assert.equal(unclearTagIn("@GPT-6 mini\u00a0Low", MODELS), "@GPT-6 mini\u00a0Low");
  // French puts this space before some marks.
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0: go", MODELS), [tagOf(OPUS)]);
  assert.equal(unclearTagIn("@Opus 5.5\u00a0: go", MODELS), null);
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0high!", MODELS), [tagOf(OPUS, "high")]);
});

test("a draft lists each model and effort once, and code tags nothing", () => {
  const draft = "@Opus 5.5\u00a0High @Opus 5.5\u00a0High @Opus 5.5\u00a0Low `@GPT-6`\n\n```\n@GPT-6\n```\n";
  assert.deepEqual(modelTagsIn(draft, MODELS), [tagOf(OPUS, "high"), tagOf(OPUS, "low")]);
  assert.deepEqual(modelTagsIn("```\nx\n```\n@GPT-6", MODELS), [tagOf(GPT)]);
  assert.deepEqual(modelTagsIn("@Opus 5\\.5", MODELS), [tagOf(OPUS)]);
});

test("a sent message reads its own tags without the model list", () => {
  const tags = [tagOf(OPUS, "high")];
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0High go", storedModels(tags, "")), tags);
});

test("a sent bare name is the host whose full label is not in the text", () => {
  const text = "@Opus 5.5 and @Opus 5.5 · GitHub Copilot";
  const tags = [tagOf(OPUS), tagOf(COPILOT)];
  assert.deepEqual(modelTagsIn(text, storedModels(tags, text)), tags);
  assert.equal(withStoredTags(text, tags), text);
});

test("an effort word of any app language names its level", () => {
  const both = "@Opus 5.5\u00a0נמוכה @Opus 5.5\u00a0גבוהה @Opus 5.5\u00a0גבוהה\u00a0במיוחד";
  assert.deepEqual(modelTagsIn(both, MODELS), [
    tagOf(OPUS, "low"),
    tagOf(OPUS, "high"),
    tagOf(OPUS, "xhigh"),
  ]);
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0عالٍ\u00a0جدًا", MODELS), [tagOf(OPUS, "xhigh")]);
});

test("a name that two hosts have tags nothing without its host", () => {
  const both = [COPILOT, OPUS];
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0High", both), []);
  assert.equal(unclearTagIn("@Opus 5.5\u00a0High", both), "@Opus 5.5\u00a0High");
});

test("a tag whose host left the list does not go to another host", () => {
  const text = "@Opus 5.5 · Claude Code\u00a0High";
  assert.deepEqual(modelTagsIn(text, [COPILOT]), []);
  assert.equal(unclearTagIn(text, [COPILOT]), text);
});

test("text after a tag is plain, unless it is the source of a host", () => {
  assert.deepEqual(modelTagsIn("@Opus 5.5 · review", [OPUS]), [tagOf(OPUS)]);
  assert.equal(unclearTagIn("@Opus 5.5 · review", [OPUS]), null);
  assert.equal(
    unclearTagIn("@Opus 5.5 · GitHub Copilot", [OPUS]),
    "@Opus 5.5 · GitHub Copilot",
  );
});

test("a text from elsewhere tags nothing, and shows the same characters", () => {
  const text = "ask @Opus 5.5\u00a0High, @opus 5\\.5 or me@site.com";
  const plain = asPlainText(text, [OPUS]);
  assert.deepEqual(modelTagsIn(plain, [OPUS]), []);
  assert.equal(unclearTagIn(plain, [OPUS]), null);
  assert.equal(plain.replaceAll("\u2060", ""), text);
  assert.match(plain, / me@site\.com$/);
});

test("a letter that grows in lower case does not move a tag", () => {
  assert.deepEqual(modelTagsIn("İncele @Opus 5.5\u00a0High", MODELS), [tagOf(OPUS, "high")]);
});

test("a message from before the tags were text gets them in its text", () => {
  assert.equal(withStoredTags("ask Opus 5.5 now", [tagOf(OPUS)]), "ask @Opus 5.5 now");
  assert.equal(withStoredTags("go", [tagOf(OPUS)]), "@Opus 5.5 go");
  assert.equal(withStoredTags("- go", [tagOf(OPUS)]), "@Opus 5.5\n\n- go");
  assert.equal(withStoredTags("`Opus 5.5` go", [tagOf(OPUS)]), "@Opus 5.5 `Opus 5.5` go");
  assert.equal(withStoredTags("ask @Opus 5.5 now", [tagOf(OPUS)]), "ask @Opus 5.5 now");
  assert.equal(withStoredTags("hi", undefined), "hi");
});

test("a hover card names the source and the effort, and each effort has its own card", () => {
  const tags = [tagOf(OPUS, "high"), tagOf(OPUS)];
  assert.deepEqual(modelTagCards(tags), [
    { name: "model:claude-code/opus:high", description: "Opus 5.5 · Claude Code · Effort: High" },
    { name: "model:claude-code/opus:", description: "Opus 5.5 · Claude Code" },
  ]);
  assert.notEqual(modelTagKey(tags[0]!), modelTagKey(tags[1]!));
});
