import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const base = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { contentPins, contentTags, editedTags, sentPins, taggedContent, unclearEditedTag, unclearTag } = await import("./tagged-content.ts");
const { joinLineComments } = await import("./line-comments.ts");
const { joinPastes } = await import("./pasted-text.ts");

const GPT = { value: "codex-cli/gpt", name: "GPT-6", label: "GPT-6 · Codex" };
const TAG = { value: GPT.value, label: GPT.label };
const comments = [{ path: "src/a.ts", line: 3, text: "ask @GPT-6" }];
const paste = "a pasted @GPT-6\n".repeat(80);
const whole = (text: string) =>
  joinLineComments(joinPastes({ text, pastes: [paste], files: [] }), comments);

test("only the typed text tags a model, not a paste or a line comment", () => {
  assert.deepEqual(contentTags(whole("hi"), [GPT]), []);
  assert.deepEqual(contentTags(whole("hi @GPT-6"), [GPT]), [TAG]);
});

test("a model whose CLI is signed out is not tagged", () => {
  assert.deepEqual(contentTags("@GPT-6", [{ ...GPT, signedOut: true }]), []);
});

test("an edit reads the tags from its text, and a plain resend keeps the stored ones", () => {
  const sent = { content: "ask GPT-6", modelTags: [TAG] };
  assert.deepEqual(editedTags(sent, "ask GPT-6 "), [TAG]);
  assert.deepEqual(editedTags(sent, "ask nobody", [GPT]), []);
  assert.deepEqual(editedTags(sent, "now ask @GPT-6"), [TAG], "the model left the list");
  assert.deepEqual(editedTags(undefined, "ask @GPT-6", [GPT]), [TAG]);
});

const CLAUDE = { value: "claude/opus", name: "Opus", label: "Opus · Claude", efforts: ["low", "high"] };
const PAID = { ...CLAUDE, value: "vendor/opus", label: "Opus · Credits" };
const claude = (effort?: string) => ({ value: CLAUDE.value, label: CLAUDE.label, ...(effort ? { effort } : {}) });

test("a draft's tag keeps its host when the list changes", () => {
  const draft = "ask @Opus\u00a0High";
  const pins = contentPins(draft, [CLAUDE]);
  assert.deepEqual(pins, { Opus: CLAUDE.value });
  assert.deepEqual(contentTags(draft, [PAID, CLAUDE], pins), [claude("high")]);
  assert.deepEqual(contentTags(draft, [PAID], pins), []);
  assert.equal(unclearTag(draft, [PAID], pins), "@Opus\u00a0High");
  // The pin stays while the model is away, and goes with its tag.
  assert.deepEqual(contentPins(`${draft} now`, [PAID], pins), pins);
  assert.deepEqual(contentPins("ask", [PAID], pins), {});
});

test("an edit keeps the host and both efforts, in another language too", () => {
  const sent = {
    content: "@Opus\u00a0נמוכה or @Opus\u00a0גבוהה",
    modelTags: [claude("low"), claude("high")],
  };
  assert.deepEqual(sentPins(sent), { Opus: CLAUDE.value });
  assert.deepEqual(editedTags(sent, `${sent.content}?`, [PAID, CLAUDE]), sent.modelTags);
  assert.equal(unclearEditedTag(sent, `${sent.content}?`, [PAID, CLAUDE]), null);
});

test("an edit whose model or effort is not available names the tag and sends no other", () => {
  const sent = { content: "@Opus\u00a0High", modelTags: [claude("high")] };
  assert.deepEqual(editedTags(sent, "@Opus\u00a0High go", [PAID]), []);
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0High go", [PAID]), "@Opus\u00a0High");
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0Medium", [CLAUDE]), "@Opus\u00a0Medium");
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0Lo", [CLAUDE]), "@Opus\u00a0Lo");
  assert.equal(unclearEditedTag(sent, sent.content, [PAID]), null, "a plain resend keeps its tags");
});

test("an old message gets its tags in the typed text and keeps its paste and comments", () => {
  assert.equal(taggedContent(whole("ask GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent(whole("ask @GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent("ask GPT-6", undefined), "ask GPT-6");
});
