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

const { typedTags } = await import("./tagged-content.ts");
const { placedTags } = await import("./model-tags.ts");
const { joinLineComments } = await import("./line-comments.ts");
const { joinPastes } = await import("./pasted-text.ts");

const TAG = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
const comments = [{ path: "src/a.ts", line: 3, text: "ask @GPT-6" }];
const paste = "a pasted @GPT-6\n".repeat(80);
const whole = (text: string) =>
  joinLineComments(joinPastes({ text, pastes: [paste], files: [] }), comments);

test("a message's tags are the recorded ones in its typed text, not a paste or a line comment", () => {
  const content = whole("hi @GPT-6");
  const typed = [{ ...TAG, at: [[3, 9]] as const }];
  assert.deepEqual(typedTags(content, typed), typed);
  const inPaste = content.indexOf("@GPT-6", 12);
  assert.deepEqual(typedTags(content, [{ ...TAG, at: [[inPaste, inPaste + 6]] }]), []);
});

test("a message with no record of a tag has none", () => {
  assert.deepEqual(typedTags("hi @GPT-6", undefined), []);
  assert.deepEqual(typedTags("hi @GPT-6", [TAG]), []);
  assert.deepEqual(placedTags("hi @GPT-6", [TAG]), []);
});
