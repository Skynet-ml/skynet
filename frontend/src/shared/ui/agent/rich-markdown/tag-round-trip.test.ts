/**
 * The rule for the places of the tagged models, on random documents: each chip on screen gives
 * exactly one tag whose place holds its text, in the same order; no word or space goes away; and
 * the text and the tags give the same chips again. A draft with no tag goes out as it did before
 * tags existed, byte for byte.
 *
 * Run more documents with `ROUND_TRIP_DOCS=100000 ROUND_TRIP_SEED=7`.
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { Node as PMNode } from "prosemirror-model";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const base = specifier.startsWith("@/")
      ? new URL(`../../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith(".") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { parseDraft, parseMarkdown, schema, serializeTagged, tagMark } = await import("./markdown.ts");
const { docModelTokens, tagRecordPlugin } = await import("./tag-records.ts");
const { placedTags } = await import("../model-tags.ts");
const { EditorState } = await import("prosemirror-state");

const TAGS = {
  "@GPT-6": { value: "codex-cli/gpt", label: "GPT-6 · Codex" },
  "@Opus 5.5\u00a0High": { value: "claude-code/opus", label: "Opus 5.5 · Claude Code", effort: "high" },
  "@q_[x]*": { value: "openrouter/q", label: "q_[x]* · OpenRouter" },
};
const MARKS = {
  strong: schema.marks.strong.create(),
  em: schema.marks.em.create(),
  strike: schema.marks.strike.create(),
  code: schema.marks.code.create(),
  link: schema.marks.link.create({ href: "https://a.com/b" }),
};
const WORDS = ["ask", "now", "x2", "שלום", "@src/a_b.ts", "@src/__init__.py", "a_b", "https://a.com/b"];
const SIGNS = [..."*_~`[](){}<>#-+=|\\!.,:;&\"'", "**", "~~", "```", "1.", "| --- |", "[a](b)", "&amp;", "<b>", "---", "==", "[a]: b", "https://a.com"];
const SPACES = [" ", " ", " ", " ", "  ", "    ", "\t", "\u00a0"];

const IMAGE = "image";
type Piece = string; // "\n" is a line break
interface Block {
  kind: "paragraph" | "heading" | "quote" | "bullets" | "numbers" | "nested" | "code";
  pieces: Piece[];
  marks: Array<{ mark: keyof typeof MARKS; from: number; to: number }>;
}

/** A small seeded random source, so that a failure repeats. */
function randomOf(seed: number) {
  let state = seed >>> 0;
  const next = () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32;
  };
  const below = (n: number) => Math.floor(next() * n);
  return { below, pick: <T>(list: readonly T[]) => list[below(list.length)]! };
}

function randomBlocks({ below, pick }: ReturnType<typeof randomOf>): Block[] {
  return Array.from({ length: 1 + below(3) }, () => {
    const pieces: Piece[] = [];
    for (let i = 1 + below(9); i > 0; i--) {
      const kind = below(10);
      if (kind < 4) pieces.push(pick(Object.keys(TAGS)));
      else if (kind < 6) pieces.push(pick(WORDS));
      else if (kind < 8) pieces.push(pick(SIGNS));
      else if (kind < 9) pieces.push(below(5) ? "\n" : IMAGE);
      if (below(4)) pieces.push(pick(SPACES));
    }
    const marks = Array.from({ length: below(4) }, () => {
      const from = below(pieces.length || 1);
      const to = from + 1 + below(below(2) ? 1 : 5);
      return { mark: pick(Object.keys(MARKS) as Array<keyof typeof MARKS>), from, to };
    });
    const kind = pick(["paragraph", "paragraph", "paragraph", "heading", "quote", "bullets", "numbers", "nested", "code"] as const);
    return { kind, pieces, marks };
  });
}

/** The document that the composer holds after its own rules for tags ran on the blocks. */
function documentOf(blocks: Block[], tagged = true): PMNode {
  const { nodes } = schema;
  const inline = ({ pieces, marks }: Block) =>
    pieces.map((piece, i) => {
      let set = marks
        .filter(({ from, to }) => i >= from && i < to)
        .reduce((all, { mark }) => MARKS[mark].addToSet(all), [] as readonly (typeof MARKS)["em"][]);
      if (piece === IMAGE) return nodes.image.create({ src: "https://a.com/i.png", alt: "a" }, null, set);
      if (piece === "\n") return nodes.hard_break.create(null, null, set);
      const tag = tagged && TAGS[piece as keyof typeof TAGS];
      if (tag) set = tagMark(tag, piece).addToSet(set);
      return schema.text(piece, set);
    });
  const paragraph = (block: Block) => nodes.paragraph.create(null, inline(block));
  const made = blocks.map((block) => {
    if (block.kind === "heading") return nodes.heading.create({ level: 2 }, inline(block).filter((node) => node.isText));
    if (block.kind === "code") return nodes.code_block.create({ params: "js" }, schema.text(block.pieces.join("") || "a"));
    if (block.kind === "quote") return nodes.blockquote.create(null, paragraph(block));
    if (block.kind === "paragraph") return paragraph(block);
    const item = nodes.list_item.create(null, paragraph(block));
    if (block.kind === "nested") {
      const inner = nodes.list_item.create(null, [paragraph(block), nodes.ordered_list.create(null, item)]);
      return nodes.blockquote.create(null, nodes.bullet_list.create(null, [inner, item]));
    }
    return (block.kind === "bullets" ? nodes.bullet_list : nodes.ordered_list).create(null, [item, item]);
  });
  const state = EditorState.create({ schema, plugins: [tagRecordPlugin(() => []).plugin] });
  const next = state.applyTransaction(state.tr.replaceWith(0, state.doc.content.size, made)).state;
  next.doc.check();
  return next.doc;
}

const chipsOf = (doc: PMNode) =>
  docModelTokens(doc).map(({ from, to, tag }) => `${doc.textBetween(from, to)} ${tag.value} ${tag.effort}`);

/** The lines of a document. Markdown has no space at the edge of a line and no empty line. */
function linesOf(doc: PMNode): string[] {
  const lines: string[] = [];
  doc.descendants((node) => {
    if (node.isTextblock) lines.push(...node.textBetween(0, node.content.size, "", "\n").split("\n"));
  });
  return lines.map((line) => line.trim()).filter(Boolean);
}

/** Each way in which a document breaks the rule. */
function breaks(doc: PMNode): string | null {
  const { text, tags } = serializeTagged(doc);
  const chips = chipsOf(doc);
  if (!chips.length) return null;
  const sent = tags
    .flatMap(({ at, ...tag }) => at!.map(([start, end]) => ({ start, end, tag })))
    .sort((a, b) => a.start - b.start)
    .map(({ start, end, tag }) => {
      const written = text.slice(start, end).replace(/\\([!-/:-@[-`{-~])/g, "$1");
      return `${written} ${tag.value} ${tag.effort}`;
    });
  if (String(sent) !== String(chips)) return "1 the tags sent are not the chips";
  if (placedTags(text, tags).length !== chips.length) return "2 a place is refused";
  const again = parseDraft(text, tags);
  if (String(chipsOf(again)) !== String(chips)) return "3 the chips do not come back";
  let spaces = 0;
  const spacesIn = (each: string) => each.match(/[^\S\n]/g)?.length ?? 0;
  doc.descendants((node) => void (spaces += spacesIn(node.text ?? "")));
  if (spacesIn(text) < spaces) return "4 a space went away";
  if (linesOf(again).join("\n") !== linesOf(doc).join("\n")) return "5 the words change";
  return null;
}

test("each chip gives one tag at its text, and the text and the tags give the chips back", () => {
  const seed = Number(process.env.ROUND_TRIP_SEED ?? 1);
  for (let i = 0; i < Number(process.env.ROUND_TRIP_DOCS ?? 1500); i++) {
    const doc = documentOf(randomBlocks(randomOf(seed * 1_000_003 + i)));
    const broken = breaks(doc);
    assert.equal(broken, null, `document ${i} of seed ${seed}: ${broken}\n${doc}\n${JSON.stringify(serializeTagged(doc))}`);
  }
});

test("formatting that stands between spaces stays, and the space next to a tag has none", () => {
  const { nodes } = schema;
  const { strong, em, strike, link } = MARKS;
  const tag = (...marks: (typeof strong)[]) =>
    schema.text("@GPT-6", tagMark(TAGS["@GPT-6"], "@GPT-6").addToSet(marks));
  const text = schema.text.bind(schema);
  for (const [content, written] of [
    [[text("ask "), tag(), text(" now", [strong])], "ask @GPT-6 **now**"],
    [[tag(), text(" ", [strong]), tag(), text(" x")], "@GPT-6 @GPT-6 x"],
    [[text("ask ", [em]), tag(em), text(" now", [em])], "*ask @GPT-6 now*"],
    [[text("a ", [strike]), text("b", [strike, strong])], "~~a **b**~~"],
    // Markdown cannot write a bold sign next to a letter. The other bold text stays.
    [
      [text("b", [strong]), text(" a"), text("(c)", [strong]), text("d "), tag()],
      "**b** a(c)d @GPT-6",
    ],
    // The sent message would hide a footnote.
    [[text("[^1]: "), tag()], "\\[^1]: @GPT-6"],
    // Formats and links that stand side by side stay apart.
    [[text("one", [strike]), text(" "), text("two", [strike]), text(" "), tag()], "~~one~~ ~~two~~ @GPT-6"],
    [[text("a", [link]), text(" "), text("b", [link]), text(" "), tag()], "[a](https://a.com/b) [b](https://a.com/b) @GPT-6"],
  ] as const) {
    const doc = nodes.doc.create(null, nodes.paragraph.create(null, [...content]));
    assert.equal(serializeTagged(doc).text, written);
    assert.equal(breaks(doc), null);
  }
});

/**
 * The words of a document that can hold a name. Brackets stand around each letter that the user did not
 * write. A Markdown sign at the edge of a place, an entity and the number of a list can count as the
 * user's: no name acts through these.
 */
function namesOf(doc: PMNode): string[] {
  let shown = "";
  const model = new Set<number>();
  doc.descendants((node) => {
    const part = node.marks.some((mark) => mark.type === schema.marks.model_part);
    for (const char of node.text ?? "\n") {
      if (part && /[\p{L}\p{N}/$@]/u.test(char)) model.add(shown.length);
      shown += char;
    }
  });
  for (const m of shown.matchAll(/&#?\w+;|^[\s\d>*+.)-]*\d+(?=[.)])/gm)) for (let i = 0; i < m[0].length; i++) model.delete(m.index + i);
  return [...shown.matchAll(/\S*[/$@]\S*/g)].map((m) =>
    [...m[0]].map((char, i) => (model.has(m.index + i) ? `⟦${char}⟧` : char)).join(""),
  );
}

test("the text that the user did not write keeps its places, and they never change what is sent", () => {
  const seed = Number(process.env.ROUND_TRIP_SEED ?? 1);
  const lettersOf = (name: string) => name.match(/⟦.⟧|./gsu) ?? [];
  let exact = 0;
  let all = 0;
  for (let i = 0; i < Number(process.env.ROUND_TRIP_DOCS ?? 1500); i++) {
    const random = randomOf(seed * 1_000_003 + i);
    const plain = documentOf(randomBlocks(random));
    const [from, to] = [0, 0].map(() => random.below(plain.content.size + 1)).sort((a, b) => a - b);
    const part = schema.marks.model_part.create();
    const doc = EditorState.create({ doc: plain }).tr.addMark(from!, to!, part).doc;
    const { text, tags, parts } = serializeTagged(doc);
    const at = `document ${i} of seed ${seed}\n${doc}\n${JSON.stringify({ text, parts })}`;
    // A draft with no record goes out by the rules from before tags, which can lose a sign. One with a
    // record is read back, so only a draft with a tag has the same text with and without parts.
    const alone = serializeTagged(plain);
    assert.deepEqual(tags, alone.tags.length ? alone.tags : [], at);
    if (alone.tags.length) assert.equal(text, alone.text, at);
    const before = namesOf(doc);
    const after = namesOf(parseMarkdown(text, tags, parts));
    if (!before.some((name) => name.includes("⟦"))) continue;
    all++;
    if (String(before) === String(after)) exact++;
    // Where no place is sure, more text counts as the model's. Less never does.
    before.forEach((name, n) => {
      const now = lettersOf(after[n] ?? "");
      const kept = lettersOf(name).every((letter, k) => !letter.startsWith("⟦") || now[k] === letter);
      assert.ok(kept, `${name} became ${after[n]}, ${at}`);
    });
  }
  assert.ok(exact > all * 0.7, `${exact} of ${all}`);
});

test("a sign that the serializer adds or takes away before a place does not move the place", () => {
  const { nodes } = schema;
  const part = schema.marks.model_part.create();
  const user = (text: string, ...marks: PMNode["marks"][number][]) => schema.text(text, marks);
  const model = (text: string, ...marks: PMNode["marks"][number][]) => schema.text(text, part.addToSet(marks));
  for (const [content, places] of [
    [[user("a*b `c` "), model("$deploy"), user(" $mine")], ["$deploy"]],
    [[user("say ", MARKS.strong), model("/name Alpha", MARKS.strong), user(" now")], ["/name Alpha"]],
    // Markdown cannot write this bold text, so its signs go away.
    [[user("a"), user("(c)", MARKS.strong), user("d "), model("@x.ts")], ["@x.ts"]],
    [[user("`` ", MARKS.code), model("$deploy", MARKS.code)], ["$deploy"]],
    // Only one place comes back for text with formatting inside.
    [[model("run "), model("$deploy", MARKS.em), model(" now"), user(" $mine")], ["run *$deploy* now"]],
    // An address can hold a name, so one place covers the whole link.
    [[user("see "), user("my ", MARKS.link), model("page", MARKS.link), user(" $mine")], ["[my page](https://a.com/b)"]],
  ] as const) {
    const doc = nodes.doc.create(null, nodes.paragraph.create(null, [...content]));
    const { text, parts } = serializeTagged(doc);
    assert.deepEqual(parts.map(([start, end]) => text.slice(start, end)), places, text);
  }
});

const paragraph = (...content: PMNode[]) =>
  schema.nodes.doc.create(null, schema.nodes.paragraph.create(null, content));

test("text goes out as typed: as before with no tag, and with a tag only needed escapes are new", () => {
  // Each row: the typed text, the text of the composer before tags existed, and the text next to a
  // tag where it is not the same.
  const rows: Array<[typed: string, untagged: string, tagged?: string]> = [
    [String.raw`grep -E '\(foo\)' a.txt`, String.raw`grep -E '\(foo\)' a.txt`, String.raw`grep -E '\\(foo\\)' a.txt`],
    [String.raw`sed 's/\d+\.\w*/x/g'`, String.raw`sed 's/\d+\.\w\*/x/g'`, String.raw`sed 's/\d+\\.\w\*/x/g'`],
    [String.raw`cd C:\Users\me\new_dir`, String.raw`cd C:\Users\me\new_dir`],
    ["cd C:\\", "cd C:\\"],
    [String.raw`\\server\share`, String.raw`\\\server\share`],
    ["SELECT * FROM t WHERE a_b = 2 * 3", "SELECT * FROM t WHERE a_b = 2 * 3"],
    ["SELECT *, count(*) FROM t", String.raw`SELECT \*, count(\*) FROM t`],
    ["ls -la --color=auto -- *.ts", String.raw`ls -la --color=auto -- \*.ts`],
    ["-- a comment", "-- a comment"],
    [String.raw`\--`, String.raw`\\--`],
    ["--", "--"],
    ["see @src/*.ts now", "see @src/*.ts now"],
    ["see @src/*.ts and @src/**/x_*.py", "see @src/*.ts and @src/**/x_*.py", String.raw`see @src/\*.ts and @src/**/x_*.py`],
    ["@src/__init__.py", "@src/__init__.py"],
    ["https://a.com/?a=1&b_c=2&amp=3", "https://a.com/?a=1&b_c=2&amp=3"],
    ["a &amp; b", "a &amp; b", String.raw`a \&amp; b`],
    ["שלום *עולם* a_b", String.raw`שלום \*עולם\* a_b`],
    ["x[0](y) [a]", String.raw`x\[0](y) [a]`],
    ["1. one", String.raw`1\. one`],
    ["~/a ~b~ <b>", "~/a ~b~ <b>"],
  ];
  for (const [typed, untagged, tagged = untagged] of rows) {
    assert.equal(serializeTagged(paragraph(schema.text(typed))).text, untagged);
    const tag = schema.text("@GPT-6", [tagMark(TAGS["@GPT-6"], "@GPT-6")]);
    const doc = paragraph(schema.text(`${typed} `), tag);
    assert.equal(serializeTagged(doc).text, `${tagged} @GPT-6`);
    assert.equal(breaks(doc), null, typed);
  }
});

test("a random draft with no tag goes out as before tags existed", () => {
  const hash = createHash("sha256");
  for (let i = 0; i < 1500; i++) {
    const { text, tags } = serializeTagged(documentOf(randomBlocks(randomOf(i)), false));
    assert.deepEqual(tags, []);
    hash.update(`${text}\0`);
  }
  // The hash of the texts that the composer wrote before tags existed (35dddf3ba).
  assert.equal(hash.digest("hex"), "67434b77520be717921d115ec04e798e37d3ed7f985435b3430c0e4b54439b06");
});

test("typed text after four spaces comes back as text, and code in a fence stays code", () => {
  for (const indent of ["    ", "\t"]) {
    const typed = [`${indent}a`, `${indent}# b `].map((line) =>
      schema.nodes.paragraph.create(null, schema.text(line)),
    );
    const draft = schema.nodes.doc.create(null, typed);
    assert.equal(String(parseDraft(serializeTagged(draft).text)), String(draft));
    const tag = schema.text("@GPT-6", [tagMark(TAGS["@GPT-6"], "@GPT-6")]);
    const tagged = paragraph(schema.text(indent), tag, schema.text(" now"));
    const { text, tags } = serializeTagged(tagged);
    assert.equal(String(parseDraft(text, tags)), String(tagged));
  }
  assert.equal(String(parseDraft("```\n    a\n```")), 'doc(code_block("    a"))');
  // Pasted text can come from anywhere.
  assert.equal(String(parseMarkdown("    a")), 'doc(code_block("a"))');
});

test("an old message with indented code keeps its code when the user edits it", () => {
  // Before the rich editor, a message was plain text that no editor wrote. Each row: the stored
  // text, and what the editor writes: the text itself, or the text of the base 35dddf3ba.
  const call = "def f(*args, **kw):\n    return `x`, __name__";
  const indented = call.replace(/^/gm, "    ");
  for (const [stored, written] of [
    [indented, `\`\`\`\n${call}\n\`\`\``],
    [`fix this:\n\n${indented}\n\nplease`, `fix this:\n\n\`\`\`\n${call}\n\`\`\`\n\nplease`],
    ["\tx = a*b*c", "\tx = a*b*c"],
    ["- step\n\n      ```\n      x = 1\n      ```", "- step\n\n  ````\n  ```\n  x = 1\n  ```\n  ````"],
  ] as const)
    assert.equal(serializeTagged(parseDraft(stored)).text, written);
  // The same holds when the message has text of a model. A draft of this editor has no such code.
  assert.match(String(parseDraft(indented, [], [[4, 7]])), /^doc\(code_block\(model_part\("def"\), " f/);
  assert.match(String(parseDraft("\t$deploy a ", [], [[1, 8]])), /^doc\(paragraph/);
});

test("a random old message gives its own text or the text from before tags existed", () => {
  const parts = ["    ", "    ", "\t", "  ", "\n", "\n", "\n\n", "- ", "1. ", "> ", "# ", "```\n", "a", "f(*x, **y)", "__name__", "`x`", "a_b", "\\(b\\)", "C:\\d", "<b>", "&amp;", " ", "שלום"];
  let kept = 0;
  for (let i = 0; i < 3000; i++) {
    const { below, pick } = randomOf(i);
    const stored = Array.from({ length: 1 + below(10) }, () => pick(parts)).join("");
    const written = serializeTagged(parseDraft(stored)).text;
    // `parseMarkdown` with no tag and the text with no tag are both as they were then.
    if (written === stored) kept++;
    else assert.equal(written, serializeTagged(parseMarkdown(stored)).text, JSON.stringify(stored));
  }
  assert.ok(kept > 300, `${kept} texts came back as they were`);
});

test("a mention keeps its path when the user adds a word to the text, in each way to read a draft", () => {
  const tag = TAGS["@GPT-6"];
  // Each way: the text before the mention, and its tags. An indent is only spaces in a draft and
  // code in an old message. This editor writes a star with an escape, so the second text is old.
  const ways = [
    ["a draft", "    read ", []],
    ["an old message", "    f(*args)\n\nread ", []],
    ["a draft with a tag", "@GPT-6 read ", [{ ...tag, at: [[0, 6]] }]],
  ] as const;
  for (const [way, before, tags] of ways)
    for (const path of ["@src/__init__.py", "@lib/_a_/b_c.ts", "@docs/a*b*.md", "@src/**/_x_*.py"]) {
      const doc = parseDraft(`${before}${path}`, tags as never);
      assert.equal(doc.firstChild!.type.name === "code_block", way === "an old message");
      const state = EditorState.create({ schema, doc });
      const added = state.apply(state.tr.insertText(" now", doc.content.size - 1)).doc;
      const { text } = serializeTagged(added);
      assert.equal(text.slice(text.indexOf("read ")), `read ${path} now`, way);
      if (!path.includes("*")) assert.ok(doc.textContent.endsWith(path), `${way} shows ${path}`);
    }
});
