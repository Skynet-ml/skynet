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

type InlineRule = Parameters<ReturnType<typeof MarkdownIt>["inline"]["ruler"]["push"]>[1];

/**
 * Tell whether the text ends in a mention such as `@src/__init__.py`. A mention starts a word or follows
 * a `_` or a `lead` sign. An `@` in a mail address or in a URL starts none.
 */
export function endsInMention(text: string, lead: RegExp): boolean {
  const mention = new RegExp(`(?<=^|${lead.source}|(?:^|[^\\p{L}\\p{N}_])_+)@\\S*$`, "u");
  const at = mention.exec(text)?.index;
  return at !== undefined && !/:\/\/[^\s)*~[]*$/.test(text.slice(0, at));
}

/**
 * Read each `_` in a mention such as `@src/__init__.py` as text, so the path stays as typed. The rest
 * is plain Markdown. This editor writes its own formats with `*`, so it loses none of them.
 */
const mentionSigns: InlineRule = (state, silent) => {
  if (silent || state.src[state.pos] !== "_") return false;
  const near = state.src.slice(Math.max(0, state.pos - 500), state.pos);
  // The signs since the last code, link or line end: an `@` in one of these is no mention, and one
  // right after it starts a mention, because the editor writes that path as typed.
  let from = near.length - state.pending.length;
  for (let i = state.tokens.length - 1; from > 0 && i >= 0; i--) {
    const { type, content, markup } = state.tokens[i]!;
    if (type !== "text" && type !== "text_special") break;
    from -= type === "text" ? content.length : markup.length;
  }
  if (!endsInMention(near.slice(Math.max(0, from)), /[\s*~[]/)) return false;
  state.pending += "_";
  state.pos++;
  return true;
};

const tokenizer = () => {
  const md = MarkdownIt("commonmark", { html: false }).enable("strikethrough");
  md.inline.ruler.before("emphasis", "mention", mentionSigns);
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
const draftReader = draftTokenizer();
const draftParser = parserOf(draftReader);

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

/** Escape also the signs of `text` that `lost` picks, on top of the escapes in `written`. */
function escapeAlso(text: string, written: string, lost: (index: number) => boolean): string {
  let out = "";
  let at = 0;
  for (let i = 0; i < text.length; i++) {
    const escaped = written.startsWith(`\\${text[i]}`, at);
    at += escaped ? 2 : 1;
    out += lost(i) || escaped ? `\\${text[i]}` : text[i];
  }
  return out;
}

type Place = { start: number; end: number; tag: ModelTag };
type State = MarkdownSerializerState & { out: string; delim: string; options: { places: Place[] } };

/** A part of a line that is not white space, with the white space before it. */
interface Piece {
  gap: string;
  /** The marks on all of that white space. */
  gapMarks: readonly Mark[];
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
  let gap = "";
  let gapMarks: readonly Mark[] = [];
  const space = (text: string, marks: readonly Mark[]) => {
    if (!text) return;
    gapMarks = gap ? gapMarks.filter((mark) => mark.isInSet(marks)) : marks;
    gap += text;
  };
  block.forEach((node) => {
    const marks = node.marks.filter((mark) => !has([mark], "code", "model_tag"));
    const text = node.text ?? IMAGE;
    const plain = node.isText && !has(node.marks, "code", "model_tag");
    const words = plain ? text.trim() : text;
    if (node.type === schema.nodes.hard_break) return space("\n", marks);
    if (plain) space(text.slice(0, text.length - text.trimStart().length), marks);
    if (plain && !words) return;
    const kind = plain ? "text" : !node.isText ? "node" : has(node.marks, "code") ? "code" : "tag";
    pieces.push({ gap, gapMarks, node, text: words, kind, marks });
    gap = "";
    if (plain) space(text.slice(text.trimEnd().length), marks);
  });
  return { pieces, tail: gap };
}

/** Write a code span whose text comes back as it is. */
function codeSpan(text: string): string {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
  const ticks = "`".repeat(longest + 1);
  const pad = /`|^ .*[^ ].* $/.test(text) ? " " : "";
  return ticks + pad + text + pad + ticks;
}

const isFormat = (mark: Mark) => mark.type.name in DELIMITERS;

/** Whether `mark` goes on from the piece before `piece` into it. */
const goesOn = (mark: Mark, piece: Piece | undefined, ends: RegExp) =>
  Boolean(piece) &&
  mark.isInSet(piece!.marks) &&
  (!piece!.gap || (mark.isInSet(piece!.gapMarks) && !ends.test(piece!.gap)));

/** The end of the run of pieces from `from` that have `mark`. */
function runEnd(pieces: Piece[], from: number, mark: Mark, ends: RegExp): number {
  let to = from + 1;
  while (goesOn(mark, pieces[to], ends)) to++;
  return to;
}

/** Take the formatting away that does not start and end at white space. */
function withoutTightFormat(pieces: Piece[], ends: RegExp): Piece[] {
  return pieces.map((piece, index) => ({
    ...piece,
    marks: piece.marks.filter((mark) => {
      let from = index;
      while (from && mark.isInSet(pieces[from - 1]!.marks) && goesOn(mark, pieces[from], ends)) from--;
      const to = runEnd(pieces, index, mark, ends);
      return !isFormat(mark) || ((!from || pieces[from]!.gap) && (!pieces[to] || pieces[to]!.gap));
    }),
  }));
}

const withoutFormat = (pieces: Piece[]) =>
  pieces.map((piece) => ({ ...piece, marks: piece.marks.filter((mark) => !isFormat(mark)) }));

/** Stands for an image in the text of a block. */
const IMAGE = "\ufffc";

/** The text that a reader of parsed Markdown sees. */
const textOf = (tokens: ReturnType<typeof draftReader.parse>): string =>
  tokens
    .map(({ type, children, content }) => {
      if (type === "softbreak" || type === "hardbreak") return "\n";
      return type === "image" ? IMAGE : children ? `${textOf(children)}\n` : content;
    })
    .join("");

/** A text with no space at the edges of its lines and no empty line: Markdown has none there. */
const linesOf = (text: string) => text.trim().replace(/\s*\n\s*/g, "\n");

const wordsOf = (text: string) => text.replace(/\s/g, "");
/** The signs that Markdown can read as syntax. */
const SIGN = /[\\`*_~[\]<>&!#+\-=.)]/;
/** After this number of read-backs, one read-back finds all signs that are left. */
const EXACT_READS = 30;

/**
 * The signs in `words` that `read` lost and that have no escape yet, by their index. It stops at the
 * first one, because its escape can bring the next ones back. Only lost backslashes go together.
 */
function lostSigns(words: string, read: string, escapes: Set<number>, all: boolean): number[] {
  const lost: number[] = [];
  let at = 0;
  for (let i = 0; i < words.length; i++) {
    if (words[i] === read[at]) {
      at++;
      continue;
    }
    if (lost.length && !all && words[i] !== "\\") break;
    let sign = i;
    // The sign that makes a number a list stands after it.
    while (/\d/.test(words[sign] ?? "")) sign++;
    // "&amp;" can keep its first signs: "&ask" for "&amp;ask".
    const entity = words.lastIndexOf("&", i);
    const name = entity > i - 40 && /^&#?\w+;/.exec(words.slice(entity, i + 40));
    if (name && entity + name[0].length > i) sign = entity;
    // Of two equal signs side by side, the first one can be the lost one.
    while (escapes.has(sign) && words[sign - 1] === words[sign]) sign--;
    if (!SIGN.test(words[sign] ?? "") || escapes.has(sign)) break;
    lost.push(sign);
    if (!all && words[i] !== "\\") break;
  }
  return lost;
}

/**
 * Write the content of a text block that is as close to the typed text as Markdown allows: read it
 * back, and escape only a sign that did not come back. Markdown cannot express all formatting: it
 * reads "a**(b)**" as plain signs. The words come first, so such formatting gives way.
 */
function writeInline(state: State, block: PMNode) {
  const { pieces, tail } = piecesOf(block);
  const heading = block.type === schema.nodes.heading;
  // Formatting cannot go over the end of a Markdown block.
  const ends = heading ? /\n/ : /\n\s*\n/;
  const text = block.textBetween(0, block.content.size, "", ({ type }) =>
    type === schema.nodes.image ? IMAGE : "\n",
  );
  const words = wordsOf(text);
  // The sent message reads "[^1]: a" as a footnote, which it does not show in its place.
  const footnotes = [...text.matchAll(/^\s*\[\^[^\]\s]+\]:/gm)].map(
    (m) => wordsOf(text.slice(0, m.index)).length,
  );
  state.write();
  const start = state.out.length;
  const count = state.options.places.length;
  const write = (chosen: Piece[], escapes: Set<number>) => {
    state.out = state.out.slice(0, start);
    state.options.places.length = count;
    writePieces(state, block, chosen, tail, ends, escapes);
    // In a list, a line has fewer spaces before it than here, so read each line with none.
    const written = state.out
      .slice(start)
      .replaceAll(`\n${state.delim}`, "\n")
      .replace(/^[ \t]+/gm, "");
    return textOf(draftReader.parse((heading ? "# " : "") + written, {}));
  };
  const choices = [() => pieces, () => withoutTightFormat(pieces, ends), () => withoutFormat(pieces)];
  for (const choice of choices) {
    const chosen = choice();
    const escapes = new Set(footnotes);
    for (let round = 1; ; round++) {
      const read = write(chosen, escapes);
      if (linesOf(read) === linesOf(text)) return;
      let lost = lostSigns(words, wordsOf(read), escapes, round > EXACT_READS);
      if (!lost.length) lost = otherSigns(pieces).filter((index) => !escapes.has(index));
      if (!lost.length) break;
      lost.forEach((index) => escapes.add(index));
    }
  }
}

/**
 * The signs that can change the text around them, by their index in the words of the block: those of
 * a link's own syntax, a backtick, and the "[" of "[a]: b", which is no text at all.
 */
function otherSigns(pieces: Piece[]): number[] {
  let at = 0;
  return pieces.flatMap(({ gap, text, kind, marks }, index) => {
    const words = wordsOf(text);
    const from = at;
    at += words.length;
    if (kind === "code" || kind === "node") return [];
    const lineStart = !index || gap.includes("\n");
    const signs = has(marks, "link") ? /[[\]`]|\\$/g : lineStart ? /^\[|`/g : /`/g;
    return [...words.matchAll(signs)].map((m) => from + m.index);
  });
}

/**
 * Write the pieces. Each one is a unit, and the white space between two pieces always stands outside
 * of the marks that end or start there. So no mark can change the text or the place of a tag.
 * `escapes` holds the signs that need an escape, by their index in the words of the block.
 */
function writePieces(
  state: State,
  block: PMNode,
  cut: Piece[],
  tail: string,
  ends: RegExp,
  escapes: Set<number>,
) {
  // Two code spans side by side would read as one with other backticks.
  const pieces = cut.reduce<Piece[]>((all, piece) => {
    const last = all.at(-1);
    const joins = last?.kind === "code" && piece.kind === "code" && !piece.gap;
    if (joins && Mark.sameSet(last.marks, piece.marks))
      all[all.length - 1] = { ...last, text: last.text + piece.text };
    else all.push(piece);
    return all;
  }, []);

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
  let word = 0;
  const escaped = (text: string, lineStart: boolean, mentions = true) =>
    (mentions ? text.split(MENTION) : [text])
      .map((part, i) => (i % 2 ? [part, part] : [part, escapeText(part, lineStart && !i)]))
      .map(([part, written]) =>
        escapeAlso(part!, written!, (i) => /\S/.test(part![i]!) && escapes.has(word++)),
      )
      .join("");
  pieces.forEach((piece, index) => {
    const { gap, node, text, kind, marks } = piece;
    const link = schema.marks.link.isInSet(marks);
    const { href, title } = link?.attrs ?? {};
    const bare =
      link && !title && /^\w+:/.test(href) && text === href && runEnd(pieces, index, link, ends) === index + 1;
    const wanted = bare ? link.removeFromSet(marks) : marks;
    const ended = active.findIndex((mark) => !mark.isInSet(wanted) || !goesOn(mark, piece, ends));
    if (ended >= 0) close(ended);
    if (gap) state.text(gap, false);
    // The mark that goes on the longest is the outer one.
    const opening = wanted
      .filter((mark) => !mark.isInSet(active))
      .sort((a, b) => runEnd(pieces, index, b, ends) - runEnd(pieces, index, a, ends));
    for (const mark of opening) {
      active.push(mark);
      state.text(DELIMITERS[mark.type.name] ?? "[", false);
    }
    const lineStart =
      !opening.length && (gap.includes("\n") || (!index && block.type !== schema.nodes.heading));
    const tag = tagMarkOf(node.marks);
    if (tag) {
      state.write();
      const start = state.out.length;
      // Signs at the edge of a tag must not join the signs next to it.
      const next = pieces[index + 1];
      state.out += escaped(text, false, !active.length && (!index || !!gap) && (!next || !!next.gap));
      state.options.places.push({ start, end: state.out.length, tag: tag.attrs.tag as ModelTag });
      return;
    }
    if (kind === "text" && !bare) {
      state.text(escaped(text, lineStart), false);
      return;
    }
    if (bare) state.text(`<${href}>`, false);
    else if (kind === "node") state.render(node, block, index);
    else state.text(codeSpan(text), false);
    word += wordsOf(text).length;
  });
  close(0);
  const rest = tail.replace(/\n+$/, "");
  if (rest) state.text(rest, false);
}

type LineState = MarkdownSerializerState & { atBlockStart?: boolean; out: string };

const serializer = new MarkdownSerializer(
  {
    ...defaultMarkdownSerializer.nodes,
    bullet_list(state, node) {
      state.renderList(node, "  ", () => "- ");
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
      if ((state as unknown as { inAutolink?: boolean }).inAutolink) {
        state.text(node.text ?? "", false);
        return;
      }
      (node.text ?? "").split(MENTION).forEach((part, i) => {
        if (!part) return;
        state.write();
        const startOfLine = Boolean(s.atBlockStart) || /(^|\n)[ >]*$/.test(s.out);
        state.text(i % 2 ? part : escapeText(part, startOfLine), false);
      });
    },
  },
  {
    ...defaultMarkdownSerializer.marks,
    strike: { open: "~~", close: "~~", mixable: true, expelEnclosingWhitespace: true },
  },
);

/** The serializer for a document with tags: it reads each text block back. */
const taggedSerializer = new MarkdownSerializer(
  {
    ...serializer.nodes,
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

/** Parse a draft into its document; only `tags` makes a tagged model. */
export function parseDraft(text: string, tags: readonly ModelTag[] = []): PMNode {
  const { source, places } = markTags(text, tags);
  if (!places.length) {
    const draft = parsePlain(text, draftParser);
    // An old message can hold text that this editor did not write, such as indented code.
    return serializeMarkdown(draft) === text ? draft : parsePlain(text);
  }
  const plain = parsePlain(text, draftParser);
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
  // The tags must not change a draft that has none.
  if (!doc.rangeHasMark(0, doc.content.size, schema.marks.model_tag))
    return { text: serializer.serialize(doc, { tightLists: true }), tags: [] };
  const places: Place[] = [];
  // `places` goes in with the options, which every state of the serializer holds.
  const options = { tightLists: true, places };
  const text = taggedSerializer.serialize(withoutMarkCharacters(doc), options);
  return { text, tags: tagRecords(places) };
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
