import MarkdownIt from "markdown-it";
import {
  MarkdownParser,
  MarkdownSerializer,
  defaultMarkdownParser,
  defaultMarkdownSerializer,
  schema as baseSchema,
  type MarkdownSerializerState,
} from "prosemirror-markdown";
import { Fragment, Schema, type Mark, type Node as PMNode } from "prosemirror-model";

import {
  TAG_LAST,
  TAG_START,
  hasTagMark,
  markTags,
  tagRecords,
  withoutTagMarks,
  type ModelToken,
} from "../model-tags";
import { NO_PARTS, joinWritten, type ModelParts } from "../model-parts";
import type { ModelTag } from "../types";

// The editor keeps the draft as Markdown text, the same text the plain
// composer sent. Tables and task lists stay plain text in the editor.
type NodeName =
  | "doc"
  | "paragraph"
  | "blockquote"
  | "horizontal_rule"
  | "heading"
  | "code_block"
  | "ordered_list"
  | "bullet_list"
  | "list_item"
  | "text"
  | "image"
  | "hard_break";
type MarkName = "em" | "strong" | "link" | "code" | "strike" | "model_tag" | "model_part";

export const schema = new Schema({
  nodes: baseSchema.spec.nodes.update("hard_break", {
    ...baseSchema.spec.nodes.get("hard_break")!,
    leafText: () => "\n",
  }).update("code_block", { ...baseSchema.spec.nodes.get("code_block")!, marks: "model_part" }),
  marks: baseSchema.spec.marks
    .update("code", { ...baseSchema.spec.marks.get("code")!, inclusive: false })
    .addToEnd("strike", {
      parseDOM: [{ tag: "s" }, { tag: "del" }, { tag: "strike" }],
      toDOM: () => ["s", 0],
    })
    // The record of a tagged model: `tag` says which one, `text` is what the tag must read. With
    // no `parseDOM`, pasted HTML cannot make one. It is last, so it stands closest to the text.
    .addToEnd("model_tag", {
      attrs: { tag: {}, text: {} },
      inclusive: false,
      toDOM: () => ["span", 0],
    })
    // Text that the user did not write. With no `parseDOM`, text that the user pastes is their own.
    .addToEnd("model_part", { inclusive: false, toDOM: () => ["span", 0] }),
}) as unknown as Schema<NodeName, MarkName>;

const tokenizer = MarkdownIt("commonmark", { html: false }).enable("strikethrough");

// A single newline in a draft is a line break, as the chat shows it.
const parser = new MarkdownParser(schema, tokenizer, {
  ...defaultMarkdownParser.tokens,
  s: { mark: "strike" },
  softbreak: { node: "hard_break" },
});

// `@path` mentions go out as typed, so the agent and the mention menu see them.
const MENTION = /((?<=^|\s)@[^\s@]+)/;

/** Escape only the characters that would start Markdown syntax in plain text. */
export function escapeText(text: string, startOfLine: boolean): string {
  let out = text
    .replace(/\\(?=[\\`*_~[\]#>!-])/g, "\\\\")
    .replace(/`/g, "\\`")
    // A `*` between spaces cannot open emphasis, so `2 * 3` stays as typed.
    .replace(/\*/g, (m, i: number, str: string) =>
      /\s/.test(str[i - 1] ?? " ") && /\s/.test(str[i + 1] ?? " ") ? m : "\\*",
    )
    .replace(/~~/g, "\\~\\~")
    .replace(/_/g, (m, i: number, str: string) =>
      /[^\W_]/.test(str[i - 1] ?? "") && /[^\W_]/.test(str[i + 1] ?? "") ? m : "\\_",
    )
    .replace(/\[(?=[^\]]*\][([])/g, "\\[");
  if (startOfLine) {
    out = out
      .replace(/^[+*-](?=\s|$)/, "\\$&")
      .replace(/^>/, "\\>")
      .replace(/^(#{1,6})(?=\s|$)/, "\\$1")
      .replace(/^(\d+)([.)])(?=\s|$)/, "$1\\$2");
  }
  return out;
}

type LineState = MarkdownSerializerState & { atBlockStart?: boolean; out: string };

// Where the serializer wrote the text of each `model_part`. A mark in the output would change how the
// text around it is escaped, so the places are kept here for the one call that runs.
let written: Array<[start: number, end: number]> = [];

/** Write text and keep its place when a `model_part` covers it. */
function writeText(state: LineState, text: string, marks: readonly Mark[]) {
  state.write();
  const start = state.out.length;
  state.text(text, false);
  if (marks.some((mark) => mark.type === schema.marks.model_part)) written.push([start, state.out.length]);
}

const serializer = new MarkdownSerializer(
  {
    ...defaultMarkdownSerializer.nodes,
    bullet_list(state, node) {
      state.renderList(node, "  ", () => "- ");
    },
    code_block(state, node) {
      // As the default does it, but text by text.
      const fence = `${(node.textContent.match(/`{3,}/gm) ?? []).sort().at(-1) ?? "``"}\``;
      state.write(`${fence}${node.attrs.params || ""}\n`);
      node.forEach((child) => writeText(state as LineState, child.text ?? "", child.marks));
      state.write("\n");
      state.write(fence);
      state.closeBlock(node);
    },
    hard_break(state, node, parent, index) {
      for (let i = index + 1; i < parent.childCount; i++)
        if (parent.child(i).type !== node.type) {
          state.write("\n");
          return;
        }
    },
    text(state, node) {
      const s = state as LineState;
      // Only the marks of `model_tag` may stay in the output, so a pasted one cannot hide a tag.
      const text = withoutTagMarks(node.text ?? "");
      if ((state as unknown as { inAutolink?: boolean }).inAutolink) {
        writeText(s, text, node.marks);
        return;
      }
      text.split(MENTION).forEach((part, i) => {
        if (!part) return;
        state.write();
        const startOfLine = Boolean(s.atBlockStart) || /(^|\n)[ >]*$/.test(s.out);
        writeText(s, i % 2 ? part : escapeText(part, startOfLine), node.marks);
      });
    },
  },
  {
    ...defaultMarkdownSerializer.marks,
    strike: { open: "~~", close: "~~", mixable: true, expelEnclosingWhitespace: true },
    model_tag: { open: TAG_START, close: TAG_LAST },
    model_part: { open: "", close: "", mixable: true },
  },
);

/** The record of a tagged model on a text node or in a mark set. */
export const tagMarkOf = (marks: readonly Mark[]) =>
  marks.find((mark) => mark.type === schema.marks.model_tag);

/** The mark that records `tag` on the text `text`. */
export const tagMark = ({ value, label, effort }: ModelTag, text: string) =>
  schema.marks.model_tag.create({ tag: { value, label, ...(effort ? { effort } : {}) }, text });

const parsePlain = (text: string): PMNode =>
  parser.parse(text) ?? schema.node("doc", null, [schema.node("paragraph")]);

/** Turn the marks of `markTags` in a parsed document into records. */
function recordTags(doc: PMNode, places: readonly ModelToken[]): PMNode {
  let index = 0;
  const convert = (node: PMNode, inCode: boolean): PMNode[] => {
    if (!node.isText) {
      const code = inCode || Boolean(node.type.spec.code);
      const children: PMNode[] = [];
      node.forEach((child) => children.push(...convert(child, code)));
      return [node.copy(Fragment.fromArray(children))];
    }
    const text = node.text ?? "";
    if (!hasTagMark(text)) return [node];
    const plain = inCode || node.marks.some((mark) => mark.type === schema.marks.code);
    const out: PMNode[] = [];
    const push = (part: string, mark?: Mark) => {
      const shown = withoutTagMarks(part);
      if (shown) out.push(schema.text(shown, mark ? mark.addToSet(node.marks) : node.marks));
    };
    let from = 0;
    for (const m of text.matchAll(new RegExp(`@${TAG_START}([^${TAG_LAST}]*${TAG_LAST}.)?`, "gsu"))) {
      const place = places[index++];
      if (plain || !place || !m[1]) continue;
      push(text.slice(from, m.index));
      push(m[0], tagMark(place.tag, withoutTagMarks(m[0])));
      from = m.index + m[0].length;
    }
    push(text.slice(from));
    return out;
  };
  return convert(doc, false)[0]!;
}

/** The document without the marks of some types. */
function withoutRecords(doc: PMNode, ...types: MarkName[]): PMNode {
  const strip = (node: PMNode): PMNode => {
    if (node.isText) return node.mark(node.marks.filter((mark) => !types.includes(mark.type.name as MarkName)));
    const children: PMNode[] = [];
    node.forEach((child) => children.push(strip(child)));
    return node.copy(Fragment.fromArray(children));
  };
  return strip(doc);
}

const PART_FIRST = "\ufdd2";
const PART_LAST = "\ufdd3";
const PART_ONLY = "\ufdd4";
const PART_MARKS = /[\ufdd2-\ufdd4]/g;
// No Markdown syntax and no entity, so that marks inside a run do not change how Markdown reads it.
const RUN = /&#?\w+;|[^\s\\`*_~[\]()<>#!+.&-]+/gu;
const SYNTAX = /[\\`*_~[\]()<>#!+.&-]/;

/** One run of a part: where it stands in the text, and the part it is from. */
interface PartRun {
  start: number;
  end: number;
  part: readonly [number, number];
}

function partRuns(text: string, parts: ModelParts): PartRun[] {
  return parts.flatMap((part) =>
    [...text.slice(part[0], part[1]).matchAll(RUN)]
      // An entity, and what can be the number of a list, must stay as they are.
      .filter((m) => !/^(?:&.*;|\d+(?=[.)]))/.test(text.slice(part[0] + m.index)))
      .map((m) => ({ start: part[0] + m.index, end: part[0] + m.index + m[0].length, part })),
  );
}

/** Put the marks of each run in the Markdown source that `markTags` made of `text`. */
function markRuns(text: string, source: string, runs: readonly PartRun[]): string {
  const at = new Map<number, string>();
  for (const { start, end } of runs) {
    const head = start + String.fromCodePoint(text.codePointAt(start)!).length;
    if (head === end) at.set(end, PART_ONLY);
    else {
      at.set(head, PART_FIRST);
      const tail = end - [...text.slice(end - 2, end)].at(-1)!.length;
      at.set(tail, (at.get(tail) ?? "") + PART_LAST);
    }
  }
  let out = "";
  let seen = 0;
  for (let i = 0; i < source.length; i++) {
    const tagMark = hasTagMark(source[i]!);
    if (!tagMark) out += at.get(seen++) ?? "";
    out += source[i];
  }
  return out + (at.get(seen) ?? "");
}

/** Turn the marks of `markRuns` in a parsed document into `model_part` marks. */
function recordParts(doc: PMNode, text: string, runs: readonly PartRun[]): PMNode | null {
  let index = 0;
  let sure = true;
  const mark = schema.marks.model_part.create();
  const convert = (node: PMNode): PMNode => {
    if (!node.isTextblock) {
      const children: PMNode[] = [];
      node.forEach((child) => children.push(convert(child)));
      return node.copy(Fragment.fromArray(children));
    }
    // The text of the block with the marks out, and the ranges that they show in it.
    const marked = node.textBetween(0, node.content.size, "", "\n");
    let shown = "";
    const ranges: Array<{ from: number; to: number; run: PartRun | undefined }> = [];
    for (const piece of marked.split(/([\ufdd2-\ufdd4])/)) {
      const before = shown.length - ([...shown.slice(-2)].at(-1)?.length ?? 0);
      const last = ranges.at(-1);
      if (piece === PART_FIRST) ranges.push({ from: before, to: -1, run: runs[index++] });
      else if (piece === PART_ONLY) ranges.push({ from: before, to: shown.length, run: runs[index++] });
      else if (piece === PART_LAST) {
        if (last?.to === -1) last.to = -2;
        else sure = false;
      } else {
        if (piece && last?.to === -2) last.to = shown.length + String.fromCodePoint(piece.codePointAt(0)!).length;
        shown += piece;
      }
    }
    if (ranges.some(({ to, run }) => to < 0 || !run)) sure = false;
    if (!sure) return node;
    const joined: Array<[number, number]> = [];
    ranges.forEach(({ from, to, run }, i) => {
      const previous = joined.at(-1);
      // The syntax and the space between two runs of one part are of that part too.
      if (previous && ranges[i - 1]!.run!.part === run!.part && !shown.slice(previous[1], from).includes("\n"))
        previous[1] = to;
      else {
        let start = from;
        const own = (previous?.[1] ?? 0);
        while (start > own && SYNTAX.test(shown[start - 1]!) && run!.start - (from - start) > run!.part[0]) start--;
        joined.push([start, to]);
      }
    });
    const inside = (at: number) => joined.find(([start, end]) => at >= start && at < end);
    const out: PMNode[] = [];
    let at = 0;
    node.forEach((child) => {
      if (!child.isText) {
        out.push(child);
        at += child.nodeSize;
        return;
      }
      const own = child.text!.replace(PART_MARKS, "");
      for (let from = 0; from < own.length; ) {
        const range = inside(at + from);
        const next = range ? range[1] : (joined.find(([start]) => start > at + from)?.[0] ?? Infinity);
        const to = Math.min(own.length, next - at);
        out.push(schema.text(own.slice(from, to), range ? mark.addToSet(child.marks) : child.marks));
        from = to;
      }
      at += own.length;
    });
    return node.copy(Fragment.fromArray(out));
  };
  const result = convert(doc);
  return sure && index === runs.length ? result : null;
}

/** The document with a `model_part` mark on all of its text. */
function allParts(doc: PMNode): PMNode {
  const cover = (node: PMNode): PMNode => {
    if (node.isText) return node.mark(schema.marks.model_part.create().addToSet(node.marks));
    const children: PMNode[] = [];
    node.forEach((child) => children.push(cover(child)));
    return node.copy(Fragment.fromArray(children));
  };
  return cover(doc);
}

/**
 * Parse a Markdown draft into an editor document. Only `tags` makes a tagged model, and `parts` are the
 * places that the user did not write; a tag never stands in one.
 */
export function parseMarkdown(
  text: string,
  tags: readonly ModelTag[] = [],
  parts: ModelParts = NO_PARTS,
): PMNode {
  const plain = parsePlain(text);
  const own = parts.length
    ? tags.map((tag) => ({
        ...tag,
        at: tag.at?.filter(([start, end]) => !parts.some(([from, to]) => from < end && to > start)),
      }))
    : tags;
  const { source, places } = markTags(text, own);
  const same = (doc: PMNode) => withoutRecords(doc, "model_tag", "model_part").eq(plain);
  if (parts.length) {
    const runs = partRuns(text, parts);
    // A run in a link's address or in a list's number changes the text. The names are what counts.
    for (const some of text.search(PART_MARKS) >= 0 ? [] : [runs, runs.filter((run) => /[/$@]/.test(text.slice(run.start, run.end)))]) {
      const marked = recordParts(parsePlain(markRuns(text, source, some)), text, some);
      const doc = marked && recordTags(marked, places);
      if (doc && same(doc)) return doc;
    }
    // No sure place: none of the text counts as the user's own.
    return allParts(plain);
  }
  if (!places.length) return plain;
  const tagged = recordTags(parsePlain(source), places);
  // The marks must never change the text itself.
  return same(tagged) ? tagged : plain;
}

/** What an editor document sends: its Markdown, its tagged models and the places the user did not write. */
export interface EditorDraft {
  text: string;
  tags: ModelTag[];
  parts: ModelParts;
}

/** Write an editor document back to the Markdown draft with its records. */
export function serializeTagged(document: PMNode): EditorDraft {
  const doc = withoutRecords(document, "model_part");
  const marked = serializer.serialize(doc, { tightLists: true });
  const text = withoutTagMarks(marked);
  const parts = doc.eq(document) ? NO_PARTS : partsOf(document, text);
  const tags: ModelTag[] = [];
  doc.descendants((node) => {
    const mark = node.isText ? tagMarkOf(node.marks) : undefined;
    if (mark) tags.push(mark.attrs.tag as ModelTag);
  });
  if (!tags.length) return { text, tags, parts };
  const places: Array<{ start: number; end: number; tag: ModelTag }> = [];
  let seen = 0;
  let start = -1;
  let clean = true;
  for (const m of marked.matchAll(/[\ufdd0\ufdd1]/g)) {
    const at = m.index - seen++;
    const opens = m[0] === TAG_START;
    clean &&= opens === (start < 0);
    if (!opens && tags[places.length]) places.push({ start, end: at, tag: tags[places.length]! });
    start = opens ? at : -1;
  }
  // A text that already has these characters gives no sure place.
  return { text, tags: clean && seen === tags.length * 2 ? tagRecords(places) : [], parts };
}

/** The places of the `model_part` marks in `text`, the Markdown of the same document without them. */
function partsOf(doc: PMNode, text: string): ModelParts {
  written = [];
  const marked = serializer.serialize(doc, { tightLists: true });
  // A bracket is escaped by what follows it, so a cut there can write another text. Then no place is sure.
  if (withoutTagMarks(marked) !== text) return text ? [[0, text.length]] : NO_PARTS;
  const at = (offset: number) => withoutTagMarks(marked.slice(0, offset)).length;
  return joinWritten([{ text, modelParts: written.map(([start, end]) => [at(start), at(end)] as const) }])
    .modelParts;
}

/** Write an editor document back to the Markdown draft the composer sends. */
export function serializeMarkdown(doc: PMNode): string {
  return serializeTagged(doc).text;
}

/**
 * Check a typed link and add `https://` when it has no scheme.
 *
 * Args:
 *   raw: the text in the link field.
 *   allowMail: also accept `mailto:` links, as the link popover does.
 *
 * Returns:
 *   The link to store, or null when it is not an HTTP(S) (or mailto) link.
 */
export function normalizeLink(raw: string, allowMail = false): string | null {
  const text = raw.trim();
  if (!text || /\s/.test(text)) return null;
  const href = /^[a-z][a-z\d+.-]*:/i.test(text) ? text : `https://${text}`;
  try {
    const url = new URL(href);
    if (url.protocol === "mailto:") return allowMail && url.pathname ? href : null;
    return (url.protocol === "http:" || url.protocol === "https:") && url.hostname ? href : null;
  } catch {
    return null;
  }
}
