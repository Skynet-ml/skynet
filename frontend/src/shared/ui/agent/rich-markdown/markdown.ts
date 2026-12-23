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
      const text = node.text ?? "";
      if ((state as unknown as { inAutolink?: boolean }).inAutolink) {
        state.text(text, false);
        return;
      }
      text.split(MENTION).forEach((part, i) => {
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
    model_tag: { open: TAG_START, close: TAG_LAST },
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

/** Parse a Markdown draft into an editor document; only `tags` makes a tagged model. */
export function parseMarkdown(text: string, tags: readonly ModelTag[] = []): PMNode {
  const plain = parsePlain(text);
  const { source, places } = markTags(text, tags);
  if (!places.length) return plain;
  const tagged = recordTags(parsePlain(source), places);
  // The marks must never change the text itself.
  return withoutTags(tagged).eq(plain) ? tagged : plain;
}

/** The document with no mark character of `model_tag` in any text or attribute. */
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
  // Only the marks of `model_tag` may be in the output, so a pasted one cannot hide a tag.
  const marked = serializer.serialize(withoutMarkCharacters(doc), { tightLists: true });
  const text = withoutTagMarks(marked);
  const tags: ModelTag[] = [];
  doc.descendants((node) => {
    const mark = node.isText ? tagMarkOf(node.marks) : undefined;
    if (mark) tags.push(mark.attrs.tag as ModelTag);
  });
  if (!tags.length) return { text, tags };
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
  // Marks that do not pair with the tags give no sure place.
  return { text, tags: clean && seen === tags.length * 2 ? tagRecords(places) : [] };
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
