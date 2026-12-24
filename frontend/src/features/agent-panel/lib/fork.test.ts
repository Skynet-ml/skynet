import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { AgentMessage } from "@/shared/ui/agent/types";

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

const { forkOpening, forkPoints, forkSlice } = await import("./fork.ts");
const { joinLineComments } = await import("../../../shared/ui/agent/line-comments.ts");
const { joinPastes } = await import("../../../shared/ui/agent/pasted-text.ts");

const user = (content: string, extra: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "user",
  content,
  ...extra,
});
const agent = (content: string): AgentMessage => ({ role: "assistant", content });

const chat = [user("first"), agent("one"), user("second"), agent("two")];

test("a user message forks before itself and refills the composer", () => {
  assert.deepEqual(forkSlice(chat, 2), { history: chat.slice(0, 2), draft: "second", modelTags: [], modelParts: [], media: [] });
});

test("a fork keeps the places in the draft that the user did not write", () => {
  const sent = joinLineComments(" /deploy now", [{ path: "src/a.ts", line: 3, text: "here" }]);
  const fork = forkSlice([user(sent, { modelParts: [[1, 8]] })], 0);
  assert.equal(fork?.draft, " /deploy now");
  assert.deepEqual(fork?.modelParts, [[1, 8]]);
});

test("a user message with media puts its media back into the composer", () => {
  const media = [{ id: "m1", name: "a.png", kind: "image" as const, url: "" }];
  const withMedia = [user("first"), agent("one"), user("second", { media })];
  assert.deepEqual(forkSlice(withMedia, 2)?.media, media);
});

test("a user message with line comments refills the composer with its text only", () => {
  const sent = joinLineComments("fix it", [{ path: "src/a.ts", line: 3, text: "here" }]);
  assert.equal(forkSlice([user(sent)], 0)?.draft, "fix it");
});

test("an assistant message forks after itself with an empty composer", () => {
  assert.deepEqual(forkSlice(chat, 1), { history: chat.slice(0, 2), draft: "", modelTags: [], modelParts: [], media: [] });
  assert.deepEqual(forkSlice(chat, 3), { history: chat, draft: "", modelTags: [], modelParts: [], media: [] });
});

test("an index that names no message gives no fork", () => {
  assert.equal(forkSlice(chat, 4), null);
  assert.equal(forkSlice(chat, -1), null);
});

test("fork points are the visible user messages with text, newest first", () => {
  const messages = [
    user("first"),
    agent("one"),
    user("auto", { hidden: true }),
    agent("two"),
    user("  "),
    user(" last "),
    user("check the build", { scheduled: { title: "Build" } }),
  ];
  assert.deepEqual(forkPoints(messages), [
    { index: 5, text: "last" },
    { index: 0, text: "first" },
  ]);
});

test("fork points show the typed text without paste, file and line comment markup", () => {
  const file = { name: "a.txt", text: "file body" };
  const typed = joinLineComments(
    joinPastes({ text: "fix it", pastes: ["long paste"], files: [file] }),
    [{ path: "src/a.ts", line: 3, text: "here" }],
  );
  const fileOnly = joinPastes({ text: "", pastes: [], files: [file] });
  const pasteOnly = joinPastes({ text: "", pastes: ["only a paste"], files: [] });
  assert.deepEqual(forkPoints([user(typed), user(fileOnly), user(pasteOnly)]), [
    { index: 1, text: "a.txt" },
    { index: 0, text: "fix it" },
  ]);
});

test("a multi-line message's fork point is on one line, as its row shows it", () => {
  assert.deepEqual(forkPoints([user("fix the bug\n  in login\n")]), [
    { index: 0, text: "fix the bug in login" },
  ]);
});

test("a file-only message's fork point collapses the file name's whitespace, as typed text does", () => {
  const files = [{ name: "Shot at 10.00\u202fAM  final.png", text: "x" }];
  assert.deepEqual(forkPoints([user(joinPastes({ text: "", pastes: [], files }))]), [
    { index: 0, text: "Shot at 10.00 AM final.png" },
  ]);
});

test("a fork copies no message ids: they name the source chat's rows", () => {
  const saved = [user("a", { id: 7 }), { ...agent("b"), id: 8 }, user("c", { id: 9 })];
  assert.deepEqual(forkSlice(saved, 2)?.history, [user("a"), agent("b")]);
  assert.deepEqual(forkSlice(saved, 1)?.history, [user("a"), agent("b")]);
});

test("a fork opens with the server's copy and its ids, or with the slice when it did not load", () => {
  const slice = [user("a"), agent("b")];
  const copy = [user("a", { id: 21 }), { ...agent("b"), id: 22 }];
  assert.equal(forkOpening(slice, copy), copy);
  assert.equal(forkOpening(slice, null), slice);
  assert.equal(forkOpening(slice, undefined), slice);
  assert.equal(forkOpening(slice, []), slice);
});

test("a fork copies no cost, but keeps the compaction summary", () => {
  const paid: AgentMessage[] = [
    {
      role: "user",
      content: "one",
      sideCents: 2,
      compaction: { summary: "s", cents: 3 } as AgentMessage["compaction"],
    },
    { role: "assistant", content: "two", stats: { cents: 4 } as AgentMessage["stats"] },
  ];
  const fork = forkSlice(paid, 1);
  assert.deepEqual(fork?.history, [
    { role: "user", content: "one", compaction: { summary: "s", cents: null } },
    { role: "assistant", content: "two" },
  ]);
  assert.equal(paid[0]?.sideCents, 2);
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
  const slice = forkSlice([user(draft, { modelTags })], 0);
  assert.equal(slice?.draft, draft);
  assert.deepEqual(slice?.modelTags, modelTags);
});

test("a fork cuts a line comment out of the middle and keeps the tags on both sides", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const start = joinLineComments("ask @GPT-6", [{ path: "a.ts", line: 3, text: "@GPT-6" }]);
  const last = `${start}\n\nand `.length;
  const modelTags = [{ ...tag, at: [[4, 10], [last, last + 6]] as Array<[number, number]> }];
  const slice = forkSlice([user(`${start}\n\nand @GPT-6`, { modelTags })], 0);
  assert.equal(slice?.draft, "ask @GPT-6\n\nand @GPT-6");
  assert.deepEqual(slice?.modelTags, [{ ...tag, at: [[4, 10], [16, 22]] }]);
});

test("a fork keeps a tag's place when space comes first and the message has a card", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const comments = [{ path: "a.ts", line: 3, text: "@GPT-6" }];
  for (const space of ["  ", "\n\n "]) {
    const typed = joinPastes({ text: `${space}ask @GPT-6`, pastes: ["or @GPT-6"], files: [] });
    const at = space.length + 4;
    const modelTags = [{ ...tag, at: [[at, at + 6]] as Array<[number, number]> }];
    for (const content of [typed, joinLineComments(typed, comments)]) {
      const slice = forkSlice([user(content, { modelTags })], 0)!;
      assert.equal(slice.draft.trimStart(), typed.trimStart());
      assert.deepEqual(
        slice.modelTags.flatMap((t) => t.at!.map(([a, b]) => slice.draft.slice(a - 4, b))),
        ["ask @GPT-6"],
      );
    }
  }
});

test("a fork keeps a tag after a line comment when space comes first and the message has a card", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const start = joinLineComments("  first", [{ path: "a.ts", line: 3, text: "@GPT-6" }]);
  const typed = joinPastes({ text: `${start}\n\nask @GPT-6`, pastes: ["or @GPT-6"], files: [] });
  const at = `${start}\n\nask `.length;
  const slice = forkSlice([user(typed, { modelTags: [{ ...tag, at: [[at, at + 6]] }] })], 0)!;
  assert.match(slice.draft, /^ {2}first\n\nask @GPT-6\n\n<pasted_text>/);
  assert.deepEqual(slice.modelTags, [{ ...tag, at: [[13, 19]] }]);
});

test("a fork of a message with no record of a tag gives plain text", () => {
  const old = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }];
  for (const modelTags of [undefined, old]) {
    const slice = forkSlice([user("ask @GPT-6", { modelTags })], 0);
    assert.equal(slice?.draft, "ask @GPT-6");
    assert.deepEqual(slice?.modelTags, []);
  }
});
