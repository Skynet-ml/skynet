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
import { NO_PARTS, joinWritten, type ModelParts } from "../model-parts";
import type { ModelTag } from "../types";

// The editor keeps the draft as Markdown text, the same text the plain
// composer sent. Tables stay plain text in the editor.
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

/** Whether a pasted list item is a done task, an open one, or no task (null). */
function checkedOf(li: HTMLElement): boolean | null {
  const own = li.getAttribute("data-checked");
  if (own !== null) return own === "true";
  const box = li.querySelector(
    ":scope > input[type=checkbox], :scope > :is(p, label):first-child > input[type=checkbox]",
  );
  return box && box.hasAttribute("checked");
}

export const schema = new Schema({
  nodes: baseSchema.spec.nodes.update("hard_break", {
    ...baseSchema.spec.nodes.get("hard_break")!,
    leafText: () => "\n",
  }).update("code_block", {
    ...baseSchema.spec.nodes.get("code_block")!,
    marks: "model_part",
    // `by_model`: the user did not write the line of the fence.
    attrs: { ...baseSchema.spec.nodes.get("code_block")!.attrs, by_model: { default: false } },
  }).update("list_item", {
    ...baseSchema.spec.nodes.get("list_item")!,
    // Whether the task is done, or null for an item that is no task.
    attrs: { checked: { default: null } },
    parseDOM: [{ tag: "li", getAttrs: (li) => ({ checked: checkedOf(li) }) }],
    toDOM: ({ attrs: { checked } }) => ["li", checked === null ? {} : { "data-checked": checked }, 0],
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
    })
    // Text that the user did not write. With no `parseDOM`, text that the user pastes is their own.
    .addToEnd("model_part", { inclusive: false, toDOM: () => ["span", 0] }),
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
  // The marks of a model's text are not in the draft, so they never start or stop a mention.
  const before = near.slice(Math.max(0, from)).replace(PART_MARKS, "");
  if (!endsInMention(before, /[\s*~[]/)) return false;
  state.pending += "_";
  state.pos++;
  return true;
};

/** The sign of a task at the start of a list item. */
const TASK = /^\[([ xX])\] /;

const tokenizer = () => {
  const md = MarkdownIt("commonmark", { html: false }).enable("strikethrough");
  md.inline.ruler.before("emphasis", "mention", mentionSigns);
  md.core.ruler.after("block", "tasks", ({ tokens }) => {
    tokens.forEach((token, i) => {
      const inline = tokens[i + 2];
      const box = token.type === "list_item_open" && inline?.type === "inline" && TASK.exec(inline.content);
      if (!box || tokens[i + 1]!.type !== "paragraph_open") return;
      token.meta = { checked: box[1] !== " " };
      inline.content = inline.content.slice(box[0].length);
    });
  });
  return md;
};
const parserOf = (from: ReturnType<typeof tokenizer>) =>
  new MarkdownParser(schema, from, {
    ...defaultMarkdownParser.tokens,
    s: { mark: "strike" },
    list_item: { block: "list_item", getAttrs: ({ meta }) => ({ checked: meta?.checked ?? null }) },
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
/** Text of one block that the user did not write: where it stands in the block, and in the output. */
interface PartRange {
  from: number;
  to: number;
  written?: [start: number, end: number];
}
interface Options {
  places: Place[];
  parts: Map<PMNode, PartRange[]>;
}
type State = MarkdownSerializerState & {
  out: string;
  delim: string;
  options: Options;
  /** The block whose text starts like a task but is none, so its "[" needs an escape. */
  noTask?: PMNode | null;
};

/** Record that the output from `start` to `end` holds text of `range`. All between two such texts is its too. */
function extend(range: PartRange, start: number, end: number) {
  const [from, to] = range.written ?? [start, end];
  range.written = [Math.min(from, start), Math.max(to, end)];
}

/**
 * Where `out`, from `skip` on, holds the characters `from` to `to` of `text`. The serializer only adds
 * signs to a text. The signs before the first character are a part of the place.
 */
function outPlace(text: string, out: string, skip: number, from: number, to: number) {
  let at = skip;
  let start = skip;
  for (let i = 0; i < to; i++) {
    if (i === from) start = at;
    while (at < out.length && out[at] !== text[i]) at++;
    at++;
  }
  return [start, Math.min(at, out.length)] as const;
}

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
  /** Where the text or the node starts in its block. */
  at: number;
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
  block.forEach((node, at) => {
    const marks = node.marks.filter((mark) => !has([mark], "code", "model_tag"));
    const text = node.text ?? IMAGE;
    const plain = node.isText && !has(node.marks, "code", "model_tag");
    const words = plain ? text.trim() : text;
    if (node.type === schema.nodes.hard_break) return space("\n", marks);
    if (plain) space(text.slice(0, text.length - text.trimStart().length), marks);
    if (plain && !words) return;
    const kind = plain ? "text" : !node.isText ? "node" : has(node.marks, "code") ? "code" : "tag";
    const lead = plain ? text.length - text.trimStart().length : 0;
    pieces.push({ gap, gapMarks, node, text: words, kind, marks, at: at + lead });
    gap = "";
    if (plain) space(text.slice(text.trimEnd().length), marks);
  });
  return { pieces, tail: gap };
}

/** Write a code span whose text comes back as it is. `skip` is the length of what stands before the text. */
function codeSpan(text: string): { out: string; skip: number } {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
  const ticks = "`".repeat(longest + 1);
  const pad = /`|^ .*[^ ].* $/.test(text) ? " " : "";
  return { out: ticks + pad + text + pad + ticks, skip: ticks.length + pad.length };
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
  if (state.noTask === block) footnotes.push(0);
  state.write();
  const start = state.out.length;
  const count = state.options.places.length;
  const write = (chosen: Piece[], escapes: Set<number>) => {
    state.out = state.out.slice(0, start);
    state.options.places.length = count;
    for (const range of state.options.parts.get(block) ?? []) delete range.written;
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

  const ranges = state.options.parts.get(block) ?? [];
  let linkStart = 0;
  const inLink = new Set<PartRange>();
  /** Record the places of the parts in `piece`, which the output holds from `start` on. */
  const cover = ({ at, text, kind }: Piece, start: number, skip = 0) => {
    const out = state.out.slice(start);
    const size = kind === "node" ? 1 : text.length;
    for (const range of ranges) {
      if (range.from >= at + size || range.to <= at) continue;
      const [from, to] =
        kind === "node"
          ? [0, out.length]
          : outPlace(text, out, skip, Math.max(0, range.from - at), Math.min(size, range.to - at));
      extend(range, start + from, start + to);
      if (active.some((mark) => has([mark], "link"))) inLink.add(range);
    }
  };

  const active: Mark[] = [];
  const close = (keep: number) => {
    while (active.length > keep) {
      const { type, attrs } = active.pop()!;
      const title = attrs.title ? ` "${attrs.title.replace(/"/g, '\\"')}"` : "";
      state.text(
        DELIMITERS[type.name] ?? `](${attrs.href.replace(/[()"]/g, "\\$&")}${title})`,
        false,
      );
      // A name in the address of a link acts too, so the user's text and the model's cannot share one.
      if (type === schema.marks.link) {
        inLink.forEach((range) => extend(range, linkStart, state.out.length));
        inLink.clear();
      }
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
      if (mark.type === schema.marks.link) linkStart = state.out.length - 1;
    }
    state.write();
    const start = state.out.length;
    const lineStart =
      !opening.length && (gap.includes("\n") || (!index && block.type !== schema.nodes.heading));
    const tag = tagMarkOf(node.marks);
    if (tag) {
      // Signs at the edge of a tag must not join the signs next to it.
      const next = pieces[index + 1];
      state.out += escaped(text, false, !active.length && (!index || !!gap) && (!next || !!next.gap));
      cover(piece, start);
      state.options.places.push({ start, end: state.out.length, tag: tag.attrs.tag as ModelTag });
      return;
    }
    if (kind === "text" && !bare) {
      state.text(escaped(text, lineStart), false);
      cover(piece, start);
      return;
    }
    if (bare) {
      state.text(`<${href}>`, false);
      cover(piece, start, 1);
    } else if (kind === "node") {
      state.render(node, block, index);
      cover(piece, start);
    } else {
      const { out, skip } = codeSpan(text);
      state.text(out, false);
      cover(piece, start, skip);
    }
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
    list_item(state, node) {
      const first = node.firstChild!;
      if (first.type === schema.nodes.paragraph) {
        if (node.attrs.checked !== null) state.write(node.attrs.checked ? "[x] " : "[ ] ");
        else if (TASK.test(first.textContent)) (state as State).noTask = first;
      }
      state.renderContent(node);
    },
    hard_break(state, node, parent, index) {
      for (let i = index + 1; i < parent.childCount; i++)
        if (parent.child(i).type !== node.type) {
          state.write("\n");
          return;
        }
    },
    text(state, node, parent, index) {
      const s = state as LineState;
      if ((state as State).noTask === parent && !index) state.text("\\", false);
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

/** The serializer for a document with tags or parts: it reads each text block back. */
const taggedSerializer = new MarkdownSerializer(
  {
    ...serializer.nodes,
    code_block(state, node, parent, index) {
      const { options } = state as State;
      state.write();
      const start = (state as State).out.length;
      defaultMarkdownSerializer.nodes.code_block!(state, node, parent, index);
      const out = (state as State).out.slice(start);
      const skip = out.indexOf("\n") + 1;
      for (const range of options.parts.get(node) ?? []) {
        const [from, to] = outPlace(node.textContent, out, skip, range.from, range.to);
        // A name in the line of the fence acts too, and an empty range is that line alone.
        if (range.from === range.to) extend(range, start, start + skip - 1);
        else extend(range, start + (/[/$@]/.test(node.attrs.params) ? 0 : from), start + to);
      }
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

/** The document without the marks of some types. Text that only these marks split is one node again. */
export function withoutRecords(doc: PMNode, ...types: MarkName[]): PMNode {
  const strip = (node: PMNode): PMNode => {
    if (node.isInline) return node.mark(node.marks.filter((mark) => !types.includes(mark.type.name as MarkName)));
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
      // A sign alone makes no name, and a mark after it can change how Markdown reads it.
      .filter((m) => /[\p{L}\p{N}/$@]/u.test(m[0]))
      // An entity, and what can be the number of a list, must stay as they are.
      .filter((m) => !m[0].startsWith("&"))
      .map((m) => ({ start: part[0] + m.index, end: part[0] + m.index + m[0].length, part }))
      .filter(
        ({ start, end }) =>
          !/^\d+[.)]/.test(text.slice(start, end + 1)) ||
          !/^[\s\d>*+.)-]*$/.test(text.slice(text.lastIndexOf("\n", start - 1) + 1, start)),
      ),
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

/** The document with the records of a model's text on all of its content. */
function allParts(doc: PMNode): PMNode {
  const cover = (node: PMNode): PMNode => {
    if (node.isInline) return node.mark(schema.marks.model_part.create().addToSet(node.marks));
    const children: PMNode[] = [];
    node.forEach((child) => children.push(cover(child)));
    const content = Fragment.fromArray(children);
    return node.type === schema.nodes.code_block
      ? node.type.create({ ...node.attrs, by_model: true }, content)
      : node.copy(content);
  };
  return cover(doc);
}

/** The words of a Markdown text with no quote sign or list number at the start of a line. */
const unquotedWords = (text: string) => wordsOf(text.replace(/^[\s>\d.]+/gm, ""));

/**
 * Parse a draft into its document. Only `tags` makes a tagged model, and `parts`
 * are the places that the user did not write; a tag never stands in one.
 */
export function parseDraft(
  text: string,
  tags: readonly ModelTag[] = [],
  parts: ModelParts = NO_PARTS,
): PMNode {
  const own = parts.length
    ? tags.map((tag) => ({
        ...tag,
        at: tag.at?.filter(([start, end]) => !parts.some(([from, to]) => from < end && to > start)),
      }))
    : tags;
  const { source, places } = markTags(text, own);
  const draft = parsePlain(text, draftParser);
  // An old message can hold text that this editor did not write, such as indented code.
  // A tag whose text is also a model's shows no chip, but its place still tells that this editor wrote it.
  const written =
    markTags(text, tags).places.length > 0 ||
    serializeMarkdown(draft) === text ||
    // Another write can drop spaces and empty lines and change list numbers, but never the other signs.
    (parts.length > 0 && unquotedWords(writeTagged(draft).text) === unquotedWords(text));
  const reader = written ? draftParser : parser;
  const plain = written ? draft : parsePlain(text);
  const same = (doc: PMNode) => withoutRecords(doc, "model_tag", "model_part").eq(plain);
  if (parts.length) {
    const runs = partRuns(text, parts);
    // A run in a link's address changes the text. The words that can hold a name are what counts.
    const names = [...text.matchAll(/\S+/g)].filter((m) => /[/$@]/.test(m[0]));
    const inName = (run: PartRun) => names.some((m) => run.start < m.index + m[0].length && run.end > m.index);
    for (const some of text.search(PART_MARKS) >= 0 ? [] : [runs, runs.filter(inName)]) {
      const marked = recordParts(parsePlain(markRuns(text, source, some), reader), text, some);
      const doc = marked && recordTags(marked, places);
      if (doc && same(doc)) return doc;
    }
    // No sure place: none of the text counts as the user's own.
    return allParts(plain);
  }
  if (!places.length) return plain;
  const tagged = recordTags(parsePlain(source, draftParser), places);
  // The marks must never change the text itself.
  return same(tagged) ? tagged : plain;
}

/** Parse Markdown from anywhere, such as pasted text. A text with records is a draft of this editor. */
export function parseMarkdown(
  text: string,
  tags: readonly ModelTag[] = [],
  parts: ModelParts = NO_PARTS,
): PMNode {
  return parts.length || markTags(text, tags).places.length
    ? parseDraft(text, tags, parts)
    : parsePlain(text);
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

/** The ranges of a text block that the user did not write. An empty one is the line of a code fence. */
function partRanges(block: PMNode): PartRange[] {
  const ranges: PartRange[] = block.attrs.by_model ? [{ from: 0, to: 0 }] : [];
  block.forEach((node, from) => {
    if (!has(node.marks, "model_part")) return;
    const to = from + node.nodeSize;
    const last = ranges.at(-1);
    if (last?.to === from && last.from < from) last.to = to;
    else ranges.push({ from, to });
  });
  return ranges;
}

/** What an editor document sends: its Markdown, its tagged models and the places the user did not write. */
export interface EditorDraft {
  text: string;
  tags: ModelTag[];
  parts: ModelParts;
}

/** Write a document with tags or parts. */
function writeTagged(document: PMNode): EditorDraft {
  const places: Place[] = [];
  const parts: Options["parts"] = new Map();
  // The text blocks go to the serializer without their `model_part` marks, so these never change the text.
  const strip = (node: PMNode): PMNode => {
    const children: PMNode[] = [];
    node.forEach((child) => children.push(node.isTextblock ? withoutRecords(child, "model_part") : strip(child)));
    const stripped = node.copy(Fragment.fromArray(children));
    if (node.isTextblock) parts.set(stripped, partRanges(node));
    return stripped;
  };
  // `places` and `parts` go in with the options, which every state of the serializer holds.
  const options = { tightLists: true, places, parts };
  const text = taggedSerializer.serialize(strip(withoutMarkCharacters(document)), options);
  const written = [...parts.values()].flat().flatMap((range) => (range.written ? [range.written] : []));
  return {
    text,
    tags: tagRecords(places),
    parts: written.length ? joinWritten([{ text, modelParts: written }]).modelParts : NO_PARTS,
  };
}

/** Write an editor document back to the Markdown draft with its records. */
export function serializeTagged(doc: PMNode): EditorDraft {
  let records = false;
  doc.descendants((node) => {
    records ||= has(node.marks, "model_tag", "model_part") || Boolean(node.attrs.by_model);
  });
  // The records must not change a draft that has none.
  return records
    ? writeTagged(doc)
    : { text: serializer.serialize(doc, { tightLists: true }), tags: [], parts: NO_PARTS };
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
