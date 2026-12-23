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
    if (specifier === "@/shared/lib/messages")
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent('export const msg = () => "Effort";')}`,
      };
    return nextResolve(specifier, context);
  },
});

const {
  modelTagCards,
  modelTagKey,
  modelTagsIn,
  modelTokenText,
  modelTokens,
  withStoredModels,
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

test("a normal space or an unknown word is no effort", () => {
  assert.deepEqual(modelTagsIn("@Opus 5.5 High", MODELS), [tagOf(OPUS)]);
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0Huge", MODELS), [tagOf(OPUS)]);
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
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0High go", withStoredModels(tags)), tags);
  // Sent in another language: the one saved effort stands.
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0גבוה go", withStoredModels(tags)), tags);
  // The list adds the levels the message did not use.
  assert.deepEqual(modelTagsIn("@Opus 5.5\u00a0Low @GPT-6", withStoredModels(tags, MODELS)), [
    tagOf(OPUS, "low"),
    tagOf(GPT),
  ]);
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
