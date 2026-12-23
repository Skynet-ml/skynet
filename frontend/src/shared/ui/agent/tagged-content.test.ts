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

const { standingTags, storedTags, typedTags } = await import("./tagged-content.ts");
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

test("a program's change of the text keeps each tag that still stands, and adds none", () => {
  const at = [[3, 9]] as const;
  assert.deepEqual(standingTags(whole("hi @GPT-6"), [{ ...TAG, at }]), [{ ...TAG, at }]);
  assert.deepEqual(standingTags("hi @GPT-6x", [{ ...TAG, at: [[3, 10]] }]), []);
  assert.deepEqual(standingTags("hi @GPT-6 @GPT-6", [{ ...TAG, at }]), [{ ...TAG, at }]);
  assert.deepEqual(standingTags("hi @GPT-6", undefined), []);
});

const HIGH = { value: "claude-code/opus", label: "Opus 5.5 · Claude Code", effort: "high" };
const other = { value: "copilot/gpt", label: "GPT-6 · Copilot" };
const STORED: Array<[string, string, Array<typeof TAG & { at?: Array<[number, number]> }>, unknown[]]> = [
  ["one place", "ask @GPT-6 now", [TAG], [{ ...TAG, at: [[4, 10]] }]],
  ["a full label", "ask @GPT-6 · Codex now", [TAG], [{ ...TAG, at: [[4, 18]] }]],
  ["an effort", "@Opus 5.5\u00a0High go", [HIGH], [{ ...HIGH, at: [[0, 14]] }]],
  ["a name without its effort", "@Opus 5.5 go", [HIGH], []],
  ["two places", "@GPT-6 and @GPT-6", [TAG], []],
  ["no @ before the name", "ask GPT-6 now", [TAG], []],
  ["an address", "mail @GPT-6@example.com", [TAG], []],
  ["code", "run `x @GPT-6 y`", [TAG], []],
  ["a paste only", whole("hello"), [TAG], []],
  ["two hosts with one name", "ask @GPT-6 now", [TAG, other], []],
  ["a place that holds", "@GPT-6 and @GPT-6", [{ ...TAG, at: [[11, 17]] }], [{ ...TAG, at: [[11, 17]] }]],
  ["a place that does not hold", "ask @GPT-6 now", [{ ...TAG, at: [[0, 6]] }], []],
];
for (const [name, content, tags, want] of STORED)
  test(`a stored tag with ${name} ${want.length ? "shows" : "is plain text"}`, () => {
    const got = storedTags(content, tags);
    assert.deepEqual(got, want);
    assert.equal(placedTags(content, got).length, got.length, "what a Retry sends is what shows");
  });
