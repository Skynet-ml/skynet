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

const { contentTags, editedTags, taggedContent } = await import("./tagged-content.ts");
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

test("an old message gets its tags in the typed text and keeps its paste and comments", () => {
  assert.equal(taggedContent(whole("ask GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent(whole("ask @GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent("ask GPT-6", undefined), "ask GPT-6");
});
