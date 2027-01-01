import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { AgentMessage } from "./types";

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

const { appendSent, sentDraft } = await import("./sent-draft.ts");
const { joinLineComments } = await import("./line-comments.ts");
const { joinPastes } = await import("./pasted-text.ts");

const user = (content: string, extra: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "user",
  content,
  ...extra,
});

test("a sent message keeps the places in the draft that the user did not write", () => {
  const sent = joinLineComments(" /deploy now", [{ path: "src/a.ts", line: 3, text: "here" }]);
  const back = sentDraft(user(sent, { modelParts: [[1, 8]] }));
  assert.equal(back.draft, " /deploy now");
  assert.deepEqual(back.parts, [[1, 8]]);
});

test("a user message with line comments gives its text and its comments", () => {
  const sent = joinLineComments("fix it", [{ path: "src/a.ts", line: 3, text: "here" }]);
  const back = sentDraft(user(sent));
  assert.equal(back.draft, "fix it");
  assert.deepEqual(
    back.comments.map(({ path, line, text }) => ({ path, line, text })),
    [{ path: "src/a.ts", line: 3, text: "here" }],
  );
});

test("a user message with tagged models puts them back into the composer", () => {
  const modelTags = [
    { value: "codex-cli/gpt", label: "GPT-6 · Codex", at: [[4, 10]] as const },
    {
      value: "claude-code/opus",
      label: "Opus 5.5 · Claude Code",
      effort: "high",
      at: [[15, 29]] as const,
    },
  ];
  const draft = "ask @GPT-6 and @Opus 5.5\u00a0High";
  const back = sentDraft(user(draft, { modelTags }));
  assert.equal(back.draft, draft);
  assert.deepEqual(back.tags, modelTags);
});

test("a sent message cuts a line comment out of the middle and keeps the tags on both sides", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const start = joinLineComments("ask @GPT-6", [{ path: "a.ts", line: 3, text: "@GPT-6" }]);
  const last = `${start}\n\nand `.length;
  const modelTags = [{ ...tag, at: [[4, 10], [last, last + 6]] as Array<[number, number]> }];
  const back = sentDraft(user(`${start}\n\nand @GPT-6`, { modelTags }));
  assert.equal(back.draft, "ask @GPT-6\n\nand @GPT-6");
  assert.deepEqual(back.tags, [{ ...tag, at: [[4, 10], [16, 22]] }]);
});

test("a sent message keeps a tag's place when space comes first and the message has a card", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const comments = [{ path: "a.ts", line: 3, text: "@GPT-6" }];
  for (const space of ["  ", "\n\n "]) {
    const typed = joinPastes({ text: `${space}ask @GPT-6`, pastes: ["or @GPT-6"], files: [] });
    const at = space.length + 4;
    const modelTags = [{ ...tag, at: [[at, at + 6]] as Array<[number, number]> }];
    for (const content of [typed, joinLineComments(typed, comments)]) {
      const back = sentDraft(user(content, { modelTags }));
      assert.equal(back.draft.trimStart(), typed.trimStart());
      assert.deepEqual(
        back.tags.flatMap((t) => t.at!.map(([a, b]) => back.draft.slice(a - 4, b))),
        ["ask @GPT-6"],
      );
    }
  }
});

test("a sent message keeps a tag after a line comment when space comes first and the message has a card", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const start = joinLineComments("  first", [{ path: "a.ts", line: 3, text: "@GPT-6" }]);
  const typed = joinPastes({ text: `${start}\n\nask @GPT-6`, pastes: ["or @GPT-6"], files: [] });
  const at = `${start}\n\nask `.length;
  const back = sentDraft(user(typed, { modelTags: [{ ...tag, at: [[at, at + 6]] }] }));
  assert.match(back.draft, /^first\n\nask @GPT-6\n\n<pasted_text>/);
  assert.deepEqual(back.tags, [{ ...tag, at: [[11, 17]] }]);
});

test("a sent message with no record of a tag gives plain text", () => {
  const old = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }];
  for (const modelTags of [undefined, old]) {
    const back = sentDraft(user("ask @GPT-6", { modelTags }));
    assert.equal(back.draft, "ask @GPT-6");
    assert.deepEqual(back.tags, []);
  }
});

const empty = { text: "", tags: [], parts: [] };

test("a sent message goes after the draft, and an empty draft adds no blank line", () => {
  assert.equal(appendSent({ ...empty, text: "mine" }, sentDraft(user("sent"))).text, "mine\n\nsent");
  assert.equal(appendSent({ ...empty, text: "  " }, sentDraft(user("sent"))).text, "sent");
  assert.equal(appendSent({ ...empty, text: "mine" }, sentDraft(user(""))).text, "mine");
});

test("the tags of the draft and of the sent message keep their places, with the cards last", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const at = (text: string) => {
    const start = text.indexOf("@GPT-6");
    return [{ ...tag, at: [[start, start + 6]] as Array<[number, number]> }];
  };
  const mine = joinPastes({ text: "use @GPT-6", pastes: ["one"], files: [] });
  const sent = joinPastes({ text: "ask @GPT-6 now", pastes: ["one", "two"], files: [] });
  const back = appendSent(
    { text: mine, tags: at(mine), parts: [[0, 3]] },
    sentDraft(user(sent, { modelTags: at(sent), modelParts: [[0, 3]] })),
  );
  assert.equal(
    back.text,
    joinPastes({ text: "use @GPT-6\n\nask @GPT-6 now", pastes: ["one", "two"], files: [] }),
  );
  assert.deepEqual(back.tags, [{ ...tag, at: [[4, 10], [16, 22]] }]);
  assert.deepEqual(back.parts, [[0, 3], [12, 15]]);
});
