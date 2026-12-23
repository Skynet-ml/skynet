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
  }).update("code_block", {
    ...baseSchema.spec.nodes.get("code_block")!,
    marks: "model_part",
    // `by_model`: the user did not write the line of the fence.
    attrs: { ...baseSchema.spec.nodes.get("code_block")!.attrs, by_model: { default: false } },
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
 * only spaces here, and the spaces at the edges of a line stay.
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
type State = MarkdownSerializerState & { out: string; delim: string; options: Options };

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
  let tail = "";
  block.forEach((node, at) => {
    const marks = node.marks.filter((mark) => !has([mark], "code", "model_tag"));
    const text = node.text ?? "";
    if (node.type === schema.nodes.hard_break) tail += "\n";
    else if (!node.isText || has(node.marks, "code", "model_tag")) {
      const kind = !node.isText ? "node" : has(node.marks, "code") ? "code" : "tag";
      pieces.push({ gap: tail, node, text, kind, marks, at });
      tail = "";
    } else {
      const words = text.trim();
      const lead = text.length - text.trimStart().length;
      tail += text.slice(0, lead);
      if (!words) return;
      pieces.push({ gap: tail, node, text: words, kind: "text", marks, at: at + lead });
      tail = text.slice(text.trimEnd().length);
    }
  });
  return { pieces, tail };
}

/** Write a code span whose text comes back as it is. `skip` is the length of what stands before the text. */
function codeSpan(text: string): { out: string; skip: number } {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
  const ticks = "`".repeat(longest + 1);
  const pad = /^`|`$|^ .*[^ ].* $/.test(text) ? " " : "";
  return { out: ticks + pad + text + pad + ticks, skip: ticks.length + pad.length };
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
    for (const range of state.options.parts.get(block) ?? []) delete range.written;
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
  let lineStart = true;
  pieces.forEach((piece, index) => {
    const { gap, node, text, kind, marks } = piece;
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
      if (mark.type === schema.marks.link) linkStart = state.out.length - 1;
    }
    state.write();
    const start = state.out.length;
    const tag = tagMarkOf(node.marks);
    if (tag) {
      state.out += escapeText(text, false);
      cover(piece, start);
      state.options.places.push({ start, end: state.out.length, tag: tag.attrs.tag as ModelTag });
    } else if (bare) {
      state.text(`<${href}>`, false);
      cover(piece, start, 1);
    } else if (kind === "node") {
      state.render(node, block, index);
      cover(piece, start);
    } else if (kind === "code") {
      const { out, skip } = codeSpan(text);
      state.text(out, false);
      cover(piece, start, skip);
    } else {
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
      cover(piece, start);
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

/** The document without the marks of some types. */
function withoutRecords(doc: PMNode, ...types: MarkName[]): PMNode {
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

/**
 * Parse a draft that this editor wrote into its document. Only `tags` makes a tagged model, and `parts`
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
  const plain = parsePlain(text, draftParser);
  const same = (doc: PMNode) => withoutRecords(doc, "model_tag", "model_part").eq(plain);
  if (parts.length) {
    const runs = partRuns(text, parts);
    // A run in a link's address changes the text. The words that can hold a name are what counts.
    const names = [...text.matchAll(/\S+/g)].filter((m) => /[/$@]/.test(m[0]));
    const inName = (run: PartRun) => names.some((m) => run.start < m.index + m[0].length && run.end > m.index);
    for (const some of text.search(PART_MARKS) >= 0 ? [] : [runs, runs.filter(inName)]) {
      const marked = recordParts(parsePlain(markRuns(text, source, some), draftParser), text, some);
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

/** Write an editor document back to the Markdown draft with its records. */
export function serializeTagged(document: PMNode): EditorDraft {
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
  const text = serializer.serialize(strip(withoutMarkCharacters(document)), options);
  const written = [...parts.values()].flat().flatMap((range) => (range.written ? [range.written] : []));
  return {
    text,
    tags: tagRecords(places),
    parts: written.length ? joinWritten([{ text, modelParts: written }]).modelParts : NO_PARTS,
  };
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
