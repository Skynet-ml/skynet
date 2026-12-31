import type { Mark, Node as PMNode } from "prosemirror-model";
import { Fragment, Slice } from "prosemirror-model";

import { placedTags, tagRecords } from "../model-tags";
import { NO_PARTS, joinWritten, type ModelParts } from "../model-parts";
import type { ModelTag } from "../types";
import { schema, tagMark, tagMarkOf, type EditorDraft } from "./markdown";

// The editor with "Format while you type" off: the document is the Markdown source itself, one
// paragraph with a line break for each line. The records of tagged models and of text that the
// user did not write stay on it, as in the formatted editor.
const { paragraph, hard_break } = schema.nodes;
const PART = schema.marks.model_part;

/** The inline nodes of a text, each with the marks. */
function inlineOf(text: string, marks: readonly Mark[] = []): PMNode[] {
  return text
    .split(/(\n)/)
    .filter(Boolean)
    .map((piece) => (piece === "\n" ? hard_break.create(null, null, marks) : schema.text(piece, marks)));
}

/** The document that shows a draft as it is written. */
export function parseSource(
  text: string,
  tags: readonly ModelTag[] = [],
  parts: ModelParts = NO_PARTS,
): PMNode {
  const places = placedTags(text, tags);
  const cuts = [0, text.length, ...parts.flat(), ...places.flatMap(({ start, end }) => [start, end])];
  const edges = [...new Set(cuts)].filter((at) => at >= 0 && at <= text.length).sort((a, b) => a - b);
  const nodes = edges.slice(1).flatMap((end, i) => {
    const start = edges[i]!;
    const place = places.find((one) => one.start <= start && one.end >= end);
    const marks: Mark[] = [];
    if (place) marks.push(tagMark(place.tag, text.slice(place.start, place.end)));
    if (parts.some(([from, to]) => from <= start && to >= end)) marks.push(PART.create());
    return inlineOf(text.slice(start, end), marks);
  });
  return schema.node("doc", null, [paragraph.create(null, Fragment.fromArray(nodes))]);
}

/** Write a document of `parseSource` back to its text, with the records. */
export function serializeSource(doc: PMNode): EditorDraft {
  const places: Array<{ start: number; end: number; tag: ModelTag }> = [];
  const parts: Array<[number, number]> = [];
  let text = "";
  doc.forEach((block, _offset, index) => {
    if (index) text += "\n";
    block.descendants((node) => {
      if (!node.isInline) return;
      const start = text.length;
      text += node.isText ? node.text! : node.type === hard_break ? "\n" : "";
      const end = text.length;
      const tag = tagMarkOf(node.marks);
      if (tag) places.push({ start, end, tag: tag.attrs.tag as ModelTag });
      if (PART.isInSet(node.marks) && end > start) parts.push([start, end]);
    });
  });
  return {
    text,
    tags: tagRecords(places),
    // `joinWritten` joins the parts that touch.
    parts: parts.length ? joinWritten([{ text, modelParts: parts }]).modelParts : NO_PARTS,
  };
}

/** Pasted text, or a dropped selection, as source text with no format. Only the records stay. */
export function sourceSlice(content: string | Slice): Slice {
  const nodes: PMNode[] = [];
  if (typeof content === "string") nodes.push(...inlineOf(content.replace(/\r\n?/g, "\n")));
  else
    content.content.descendants((node) => {
      if (node.isTextblock && nodes.length) nodes.push(hard_break.create());
      if (!node.isInline) return;
      const kept = node.marks.filter((mark) => mark.type === PART || tagMarkOf([mark]));
      if (node.isText) nodes.push(...inlineOf(node.text!, kept));
      else if (node.type === hard_break) nodes.push(hard_break.create(null, null, kept));
    });
  return Slice.maxOpen(Fragment.from(paragraph.create(null, Fragment.fromArray(nodes))));
}
