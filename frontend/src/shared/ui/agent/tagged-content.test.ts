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
const { moveTags, placedTags, restoreTags } = await import("./model-tags.ts");
const { joinLineComments, splitLineComments } = await import("./line-comments.ts");
const { joinPastes, splitPastes, withFilePaths } = await import("./pasted-text.ts");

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

// Every change of a text that has tags, on every order of its text and blocks. Each name stands
// more than once, also in the blocks; only the ones after "or" and "then" are tags.
const BLOCKS = {
  file: '<attached_file name="a.csv" id="f1">\nor @GPT-6 then @Opus 5.5\u00a0High\n</attached_file>',
  paste: "<pasted_text>\nor @GPT-6 then @Opus 5.5\u00a0High\n</pasted_text>",
  comment: '<line_comment path="a.ts" line="3">\nor @GPT-6 then @Opus 5.5\u00a0High\n</line_comment>',
};
const FIRST = "ask @GPT-6 or @GPT-6 here";
const SECOND = "@Opus 5.5\u00a0High then @Opus 5.5\u00a0High and @GPT-6";
const ORDERS: Record<string, (block: string) => string[]> = {
  "no block": () => [FIRST, SECOND],
  "a block at the start": (block) => [block, FIRST, SECOND],
  "a block in the middle": (block) => [FIRST, block, SECOND],
  "a block at the end": (block) => [FIRST, SECOND, block],
  "several blocks": (block) => [block, FIRST, block, BLOCKS.file, SECOND, BLOCKS.comment, block],
};
const trimmedDraft = (text: string) => splitPastes(text).text.trim();
const CUTS: Record<string, (text: string) => string> = {
  "the draft without its cards": (text) => splitPastes(text).text,
  "the draft that the hook keeps": trimmedDraft,
  "a fork without line comments": (text) => splitLineComments(text).rest,
  "the typed text of a message": (text) => splitPastes(splitLineComments(text).rest).text,
  "a trimmed edit": (text) => text.trim(),
  "a stored draft without its files": (text) => joinPastes({ ...splitPastes(text), files: [] }),
  "a send with answers, file paths and line comments": (text) =>
    `"Which?"="or @GPT-6"\n\n${joinLineComments(withFilePaths(text.trim(), ["files/a.csv"]), comments)}`,
};
/** The tagged names with the word before each, and the effort of its record. */
const named = (text: string, tags: ReadonlyArray<{ effort?: string; at?: ReadonlyArray<readonly [number, number]> }>) =>
  tags.flatMap(({ effort, at }) =>
    (at ?? []).map(([start, end]) => [text.slice(text.lastIndexOf(" ", start - 2) + 1, end), effort]),
  );
const NAMED = [
  ["or @GPT-6", undefined],
  ["then @Opus 5.5\u00a0High", "high"],
];
for (const [order, parts] of Object.entries(ORDERS))
  for (const [kind, block] of Object.entries(BLOCKS)) {
    const content = `  ${parts(block).join("\n\n")}\n`;
    const first = content.indexOf(FIRST) + FIRST.lastIndexOf("@");
    const second = content.indexOf(SECOND) + SECOND.indexOf("then ") + 5;
    const tags = [
      { ...TAG, at: [[first, first + 6]] as const },
      { ...HIGH, at: [[second, second + 14]] as const },
    ];
    for (const [name, cut] of Object.entries(CUTS))
      test(`tags keep their places in ${name}: ${order} (${kind})`, () => {
        const moved = moveTags(content, tags, cut);
        assert.deepEqual(named(cut(content), moved), NAMED);
        assert.deepEqual(restoreTags(content, moved, cut), tags, "and back");
      });
    test(`tags stay after a program's change and a reload: ${order} (${kind})`, () => {
      assert.deepEqual(standingTags(content, tags), tags);
      assert.deepEqual(storedTags(content, tags), tags);
    });
  }

// A text can hold the characters that mark a tag's place; a pasted log can have any of them.
const NONCHARACTERS = Array.from({ length: 32 }, (_, i) => String.fromCharCode(0xfdd0 + i));
for (const [order, parts] of Object.entries(ORDERS))
  for (const [name, cut] of Object.entries(CUTS))
    test(`tags stay when a card holds mark characters, in ${name}: ${order}`, () => {
      const block = BLOCKS.paste.replace("or", NONCHARACTERS.slice(0, 5).join(""));
      const content = `  ${parts(block).join("\n\n")}\n\n${block}`;
      const first = content.indexOf(FIRST) + FIRST.lastIndexOf("@");
      const tags = [{ ...TAG, at: [[first, first + 6]] as const }];
      const moved = moveTags(content, tags, cut);
      assert.deepEqual(named(cut(content), moved), [NAMED[0]]);
      assert.deepEqual(restoreTags(content, moved, cut), tags, "and back");
      assert.deepEqual(standingTags(content, tags), tags);
      assert.deepEqual(storedTags(content, tags), tags);
    });

test("tags stay when the change itself adds mark characters", () => {
  const tags = [{ ...TAG, at: [[4, 10]] as const }];
  const answer = (text: string) => `${NONCHARACTERS[1]}${NONCHARACTERS[0]}\n\n${text}`;
  assert.deepEqual(moveTags("ask @GPT-6", tags, answer), [{ ...TAG, at: [[8, 14]] }]);
  assert.deepEqual(restoreTags("ask @GPT-6", [{ ...TAG, at: [[8, 14]] }], answer), tags);
});

test("tags stay while two mark characters are free, and go away after that", () => {
  const tags = [{ ...TAG, at: [[4, 10]] as const }];
  const kept = (used: string[]) => moveTags(`ask @GPT-6 ${used.join("")}`, tags, (text) => text);
  assert.deepEqual(kept(NONCHARACTERS.slice(0, 30)), tags);
  assert.deepEqual(kept(NONCHARACTERS.slice(2)), tags);
  assert.deepEqual(kept(NONCHARACTERS.slice(1)), []);
  assert.deepEqual(kept(NONCHARACTERS), []);
});

// The two changes that a saved draft goes through. A card makes `splitPastes` trim the space
// before the typed text, and with no card that space stays.
const CARD = { name: "a.csv", id: "f1", text: "or @GPT-6" };
for (const space of [" ", "\n", "\n\n  ", "\u00a0"])
  for (const pastes of [[], ["or @GPT-6"]]) {
    const title = `${JSON.stringify(space)} first${pastes.length ? " and a paste" : ""}`;
    const text = joinPastes({ text: `${space}${FIRST}`, pastes, files: [] });
    const first = space.length + FIRST.lastIndexOf("@");
    const tags = [{ ...TAG, at: [[first, first + 6]] as const }];
    test(`tags stay when a card is added: ${title}`, () => {
      const parts = splitPastes(text);
      const next = joinPastes({ ...parts, files: [CARD] });
      const now = restoreTags(next, moveTags(text, tags, trimmedDraft), trimmedDraft);
      assert.deepEqual(named(next, now), [NAMED[0]]);
      assert.equal(placedTags(next, now).length, 1);
    });
    test(`tags stay when a draft with a card is stored and read back: ${title}`, () => {
      const draft = `${space}${joinPastes({ text: FIRST, pastes, files: [CARD] })}`;
      const stored = CUTS["a stored draft without its files"]!;
      const saved = JSON.parse(JSON.stringify({ text: stored(draft), tags: moveTags(draft, tags, stored) }));
      assert.equal(saved.text.includes("attached_file"), false);
      assert.deepEqual(named(saved.text, saved.tags), [NAMED[0]]);
      assert.equal(placedTags(saved.text, saved.tags).length, 1);
    });
  }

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
  [
    "one place after a block",
    `${BLOCKS.comment}\n\nask @GPT-6 now\n\n${BLOCKS.paste}\n\nplease`,
    [TAG],
    [{ ...TAG, at: [[BLOCKS.comment.length + 6, BLOCKS.comment.length + 12]] }],
  ],
  ["a place that does not hold", "ask @GPT-6 now", [{ ...TAG, at: [[0, 6]] }], []],
];
for (const [name, content, tags, want] of STORED)
  test(`a stored tag with ${name} ${want.length ? "shows" : "is plain text"}`, () => {
    const got = storedTags(content, tags);
    assert.deepEqual(got, want);
    assert.equal(placedTags(content, got).length, got.length, "what a Retry sends is what shows");
  });
