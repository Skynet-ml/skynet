import MarkdownIt from "markdown-it";
import {
  MarkdownParser,
  MarkdownSerializer,
  defaultMarkdownParser,
  defaultMarkdownSerializer,
  schema as baseSchema,
  type MarkdownSerializerState,
} from "prosemirror-markdown";
import { Fragment, Mark, Schema, type Node as PMNode } from "prosemirror-model";

import {
  TAG_LAST,
  TAG_START,
  hasTagMark,
  markTags,
  tagRecords,
  withoutTagMarks,
  type ModelToken,
} from "../model-tags";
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
type MarkName = "em" | "strong" | "link" | "code" | "strike" | "model_tag";

export const schema = new Schema({
  nodes: baseSchema.spec.nodes.update("hard_break", {
    ...baseSchema.spec.nodes.get("hard_break")!,
    leafText: () => "\n",
  }),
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
    }),
}) as unknown as Schema<NodeName, MarkName>;

const tokenizer = () => {
  const md = MarkdownIt("commonmark", { html: false }).enable("strikethrough");
  // The "_" in a mention such as `@src/__init__.py` is a part of the path and no emphasis.
  md.inline.ruler.before("emphasis", "mention", (state, silent) => {
    if (state.src[state.pos] !== "_") return false;
    const before = state.src.slice(Math.max(0, state.pos - 500), state.pos);
    if (!/(^|[\s*~[])@[^\s@]*$/.test(before)) return false;
    if (!silent) state.pending += "_";
    state.pos++;
    return true;
  });
  return md;
};
const parserOf = (from: ReturnType<typeof tokenizer>) =>
  new MarkdownParser(schema, from, {
    ...defaultMarkdownParser.tokens,
    s: { mark: "strike" },
    // A single newline in a draft is a line break, as the chat shows it.
    softbreak: { node: "hard_break" },
  });

const parser = parserOf(tokenizer());
/**
 * Reads what this editor wrote. It writes code only in fences and each space as typed, so an indent is
 * only spaces here, and the spaces at the edges of a paragraph's lines stay.
 */
const draftTokenizer = () => {
  const md = tokenizer().disable("code");
  // The paragraph rule is the last one, and it trims its text.
  const paragraph = md.block.ruler.getRules("").at(-1)!;
  md.block.ruler.at("paragraph", (state, start, end, silent) => {
    const found = paragraph(state, start, end, silent);
    state.tokens.at(-2)!.content = state.getLines(start, state.line, state.blkIndent, false);
    return found;
  });
  md.inline.ruler.at("newline", (state, silent) => {
    if (state.src[state.pos] !== "\n") return false;
    if (!silent) state.push("softbreak", "br", 0);
    state.pos++;
    return true;
  });
  return md;
};
const draftParser = parserOf(draftTokenizer());

// A `@path` mention keeps its "_", so the agent and the mention menu see the path.
const MENTION = /((?<=^|\s)@[^\s@]+)/;
const MENTION_INSIDE = /((?<=\s)@[^\s@]+)/;

/** Escape only the characters that would start Markdown syntax in plain text. */
export function escapeText(text: string, startOfLine: boolean): string {
  let out = text
    .replace(/\\(?=[!-/:-@[-`{-~]|$)/g, "\\\\")
    .replace(/&(?=#?\w+;)/g, "\\&")
    .replace(/`/g, "\\`")
    // A `*` between spaces cannot open emphasis, so `2 * 3` stays as typed.
    .replace(/\*/g, (m, i: number, str: string) =>
      /\s/.test(str[i - 1] ?? "") && /\s/.test(str[i + 1] ?? "") ? m : "\\*",
    )
    .replace(/~~/g, "\\~\\~")
    .replace(/_/g, (m, i: number, str: string) =>
      /[^\W_]/.test(str[i - 1] ?? "") && /[^\W_]/.test(str[i + 1] ?? "") ? m : "\\_",
    )
    .replace(/\[(?=[^\]]*\][([])/g, "\\[");
  if (startOfLine) {
    out = out
      .replace(/^([+*-](?=\s|$)|-[-\s]*$)/, "\\$&")
      .replace(/^>/, "\\>")
      .replace(/^(#{1,6})(?=\s|$)/, "\\$1")
      .replace(/^(\d+)([.)])(?=\s|$)/, "$1\\$2");
  }
  return out;
}

/** Escape each of `signs` that has no escape yet. */
const escapeAlso = (text: string, signs: string) =>
  text.replace(/\\?./gsu, (m) => (signs.includes(m) ? `\\${m}` : m));

type Place = { start: number; end: number; tag: ModelTag };
type State = MarkdownSerializerState & { out: string; delim: string; options: { places: Place[] } };

/** A part of a line that is not white space, with the white space before it. */
interface Piece {
  gap: string;
  node: PMNode;
  /** The text without the white space at its edges. A code span and a tag keep theirs. */
  text: string;
  kind: "text" | "code" | "tag" | "node";
  marks: readonly Mark[];
}

const DELIMITERS: Partial<Record<string, string>> = { strong: "**", em: "*", strike: "~~" };
const has = (marks: readonly Mark[], ...names: MarkName[]) =>
  marks.some((mark) => names.includes(mark.type.name as MarkName));

/** Cut a text block into its pieces, and the white space after the last one. */
function piecesOf(block: PMNode): { pieces: Piece[]; tail: string } {
  const pieces: Piece[] = [];
  let tail = "";
  block.forEach((node) => {
    const marks = node.marks.filter((mark) => !has([mark], "code", "model_tag"));
    const text = node.text ?? "";
    if (node.type === schema.nodes.hard_break) tail += "\n";
    else if (!node.isText || has(node.marks, "code", "model_tag")) {
      const kind = !node.isText ? "node" : has(node.marks, "code") ? "code" : "tag";
      pieces.push({ gap: tail, node, text, kind, marks });
      tail = "";
    } else {
      const words = text.trim();
      tail += text.slice(0, text.length - text.trimStart().length);
      if (!words) return;
      pieces.push({ gap: tail, node, text: words, kind: "text", marks });
      tail = text.slice(text.trimEnd().length);
    }
  });
  return { pieces, tail };
}

/** Write a code span whose text comes back as it is. */
function codeSpan(text: string): string {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
  const ticks = "`".repeat(longest + 1);
  const pad = /^`|`$|^ .*[^ ].* $/.test(text) ? " " : "";
  return ticks + pad + text + pad + ticks;
}

const isFormat = (mark: Mark) => mark.type.name in DELIMITERS;

/** The end of the run of pieces from `from` that have `mark`. */
function runEnd(pieces: Piece[], from: number, mark: Mark, ends: RegExp): number {
  let to = from + 1;
  while (pieces[to] && mark.isInSet(pieces[to]!.marks) && !ends.test(pieces[to]!.gap)) to++;
  return to;
}

/** Take the formatting away that does not start and end at white space. */
function withoutTightFormat(pieces: Piece[], ends: RegExp): Piece[] {
  return pieces.map((piece, index) => ({
    ...piece,
    marks: piece.marks.filter((mark) => {
      let from = index;
      while (from && mark.isInSet(pieces[from - 1]!.marks) && !ends.test(pieces[from]!.gap)) from--;
      const to = runEnd(pieces, index, mark, ends);
      return !isFormat(mark) || ((!from || pieces[from]!.gap) && (!pieces[to] || pieces[to]!.gap));
    }),
  }));
}

/**
 * Write the content of a text block. Markdown cannot express all formatting: it reads "a**(b)**" as
 * plain signs. The words come first, so formatting that does not read back gives way.
 */
function writeInline(state: State, block: PMNode) {
  const { pieces, tail } = piecesOf(block);
  // Formatting cannot go over the end of a Markdown block.
  const ends = block.type === schema.nodes.heading ? /\n/ : /\n\s*\n/;
  const words = (text: string) => text.replace(/\s/g, "");
  state.write();
  const start = state.out.length;
  const count = state.options.places.length;
  const reads = () => {
    const written = state.out.slice(start).replaceAll(`\n${state.delim}`, "\n");
    return words(parsePlain(written, draftParser).textContent) === words(block.textContent);
  };
  const plain = () =>
    pieces.map((piece) => ({ ...piece, marks: piece.marks.filter((mark) => !isFormat(mark)) }));
  for (const choice of [() => pieces, () => withoutTightFormat(pieces, ends), plain]) {
    state.out = state.out.slice(0, start);
    state.options.places.length = count;
    const chosen = choice();
    writePieces(state, block, chosen, tail, ends);
    if (!chosen.some(({ marks }) => marks.some(isFormat)) || reads()) return;
  }
}

/**
 * Write the pieces. Each one is a unit, and the white space between two pieces always stands outside
 * of the marks that end or start there. So no mark can change the text or the place of a tag.
 */
function writePieces(state: State, block: PMNode, cut: Piece[], tail: string, ends: RegExp) {
  // Two code spans side by side would read as one with other backticks.
  const pieces = cut.reduce<Piece[]>((all, piece) => {
    const last = all.at(-1);
    const joins = last?.kind === "code" && piece.kind === "code" && !piece.gap;
    if (joins && Mark.sameSet(last.marks, piece.marks))
      all[all.length - 1] = { ...last, text: last.text + piece.text };
    else all.push(piece);
    return all;
  }, []);
  // A "[" in one node can pair with a "](" in a later one, and "[a]: b" would be no text at all.
  const pairs = /\][([]|^\s*\[[^\]]*\]:/m.test(block.textContent);
  const strikes = pieces.some(({ marks }) => has(marks, "strike"));

  const active: Mark[] = [];
  const close = (keep: number) => {
    while (active.length > keep) {
      const { type, attrs } = active.pop()!;
      const title = attrs.title ? ` "${attrs.title.replace(/"/g, '\\"')}"` : "";
      state.text(
        DELIMITERS[type.name] ?? `](${attrs.href.replace(/[()"]/g, "\\$&")}${title})`,
        false,
      );
    }
  };
  let lineStart = true;
  pieces.forEach(({ gap, node, text, kind, marks }, index) => {
    const link = schema.marks.link.isInSet(marks);
    const { href, title } = link?.attrs ?? {};
    const bare =
      link && !title && /^\w+:/.test(href) && text === href && runEnd(pieces, index, link, ends) === index + 1;
    const wanted = bare ? link.removeFromSet(marks) : marks;
    const ended = active.findIndex((mark) => !mark.isInSet(wanted));
    close(ends.test(gap) ? 0 : ended < 0 ? active.length : ended);
    if (gap) state.text(gap, false);
    lineStart ||= gap.includes("\n");
    // The mark that goes on the longest is the outer one.
    const opening = wanted
      .filter((mark) => !mark.isInSet(active))
      .sort((a, b) => runEnd(pieces, index, b, ends) - runEnd(pieces, index, a, ends));
    for (const mark of opening) {
      active.push(mark);
      state.text(DELIMITERS[mark.type.name] ?? "[", false);
    }
    const tag = tagMarkOf(node.marks);
    if (tag) {
      state.write();
      const start = state.out.length;
      state.out += escapeText(text, false);
      state.options.places.push({ start, end: state.out.length, tag: tag.attrs.tag as ModelTag });
    } else if (bare) state.text(`<${href}>`, false);
    else if (kind === "node") state.render(node, block, index);
    else if (kind === "code") state.text(codeSpan(text), false);
    else {
      state.write();
      let out = text
        .split(/[\s*~[]/.test(state.out.at(-1) ?? " ") ? MENTION : MENTION_INSIDE)
        .map((part, i) =>
          i % 2 ? escapeText(part, false).replace(/\\_/g, "_") : escapeText(part, lineStart && !i),
        )
        .join("");
      if (link || pairs) out = escapeAlso(out, link ? "[]" : "[");
      if (strikes) out = escapeAlso(out, "~");
      // A line of "=" would make the line before it a heading.
      if (gap.includes("\n")) out = out.replace(/^=+$/, "\\$&");
      // A "#" at the end of a heading would close it.
      if (block.type === schema.nodes.heading && index === pieces.length - 1)
        out = out.replace(/(?<!\\)#$/, "\\#");
      state.text(out, false);
    }
    lineStart = false;
  });
  close(0);
  const rest = tail.replace(/\n+$/, "");
  if (rest) state.text(rest, false);
}

const serializer = new MarkdownSerializer(
  {
    ...defaultMarkdownSerializer.nodes,
    bullet_list(state, node) {
      state.renderList(node, "  ", () => "- ");
    },
    heading(state, node) {
      state.write(`${"#".repeat(node.attrs.level)} `);
      writeInline(state as State, node);
      state.closeBlock(node);
    },
    paragraph(state, node) {
      writeInline(state as State, node);
      state.closeBlock(node);
    },
  },
  {},
);

/** The record of a tagged model on a text node or in a mark set. */
export const tagMarkOf = (marks: readonly Mark[]) =>
  marks.find((mark) => mark.type === schema.marks.model_tag);

/** The mark that records `tag` on the text `text`. */
export const tagMark = ({ value, label, effort }: ModelTag, text: string) =>
  schema.marks.model_tag.create({ tag: { value, label, ...(effort ? { effort } : {}) }, text });

const parsePlain = (text: string, from = parser): PMNode =>
  from.parse(text) ?? schema.node("doc", null, [schema.node("paragraph")]);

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

/** The document with no record of a tagged model. */
function withoutTags(doc: PMNode): PMNode {
  const strip = (node: PMNode): PMNode => {
    if (node.isText) return node.mark(node.marks.filter((mark) => mark.type !== schema.marks.model_tag));
    const children: PMNode[] = [];
    node.forEach((child) => children.push(strip(child)));
    return node.copy(Fragment.fromArray(children));
  };
  return strip(doc);
}

/** Parse a draft that this editor wrote into its document; only `tags` makes a tagged model. */
export function parseDraft(text: string, tags: readonly ModelTag[] = []): PMNode {
  const { source, places } = markTags(text, tags);
  const plain = parsePlain(text, draftParser);
  if (!places.length) return plain;
  const tagged = recordTags(parsePlain(source, draftParser), places);
  // The marks must never change the text itself.
  return withoutTags(tagged).eq(plain) ? tagged : plain;
}

/** Parse Markdown from anywhere, such as pasted text. A text with `tags` is a draft of this editor. */
export function parseMarkdown(text: string, tags: readonly ModelTag[] = []): PMNode {
  return markTags(text, tags).places.length ? parseDraft(text, tags) : parsePlain(text);
}

/** The document with no mark character of `markTags`: a draft with one could not get its tags back. */
function withoutMarkCharacters(doc: PMNode): PMNode {
  const json = JSON.stringify(doc);
  if (!hasTagMark(json)) return doc;
  const clean = JSON.parse(json, (_key, value: unknown) => {
    if (typeof value === "string") return withoutTagMarks(value);
    // ProseMirror allows no empty text node.
    return Array.isArray(value) ? value.filter((item) => item?.text !== "") : value;
  });
  return schema.nodeFromJSON(clean);
}

/** Write an editor document back to the Markdown draft and the places of its tagged models. */
export function serializeTagged(doc: PMNode): { text: string; tags: ModelTag[] } {
  const places: Place[] = [];
  // `places` goes in with the options, which every state of the serializer holds.
  const options = { tightLists: true, places };
  return { text: serializer.serialize(withoutMarkCharacters(doc), options), tags: tagRecords(places) };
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
