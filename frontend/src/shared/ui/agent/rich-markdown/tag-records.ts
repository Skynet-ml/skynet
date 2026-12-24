/** The records of tagged models in the editor: who can make one, and when one goes away. */

import { isHistoryTransaction } from "prosemirror-history";
import type { Mark, Node as PMNode } from "prosemirror-model";
import { Plugin, PluginKey, type EditorState, type Transaction } from "prosemirror-state";

import { modelTokens, tagStands, type TaggableModel } from "../model-tags";
import type { ModelTag } from "../types";
import { schema, tagMark, tagMarkOf } from "./markdown";

/** On a transaction: a program set the document, so nothing in it is new from the user. */
export const EXTERNAL = "rich-markdown-external";
/** On a transaction: the user typed or picked the text that it inserts. */
const TYPED = "rich-markdown-typed";
/** On a transaction: the first list of models arrived, so names typed before it can now tag. */
const LOADED = "rich-markdown-models-loaded";

type Range = readonly [from: number, to: number];

const typedRanges = new PluginKey<readonly Range[]>("rich-markdown-typed-ranges");
const NBSP = "\u00a0";

/** One tagged model in a document. */
export interface DocModelToken {
  from: number;
  nameEnd: number;
  to: number;
  tag: ModelTag;
}

/** The tagged models of a document in order, with their positions in it. */
export function docModelTokens(doc: PMNode): DocModelToken[] {
  const out: DocModelToken[] = [];
  doc.descendants((node, pos) => {
    const mark = node.isText ? tagMarkOf(node.marks) : undefined;
    if (!mark) return;
    const tag = mark.attrs.tag as ModelTag;
    const to = pos + node.nodeSize;
    out.push({
      from: pos,
      nameEnd: tag.effort ? pos + node.text!.indexOf(NBSP) : to,
      to,
      tag,
    });
  });
  return out;
}

/** Put the user's pick in the text: `text` replaces a range and `tag` records it. */
export function insertTag(
  tr: Transaction,
  tag: ModelTag,
  text: string,
  from: number,
  to: number,
): Transaction {
  tr.insertText(text, from, to);
  return tr
    .addMark(from, from + text.length, tagMark(tag, text))
    .removeStoredMark(schema.marks.model_tag)
    .setMeta(TYPED, true);
}

/** Tag the names that the user typed before the first list of models arrived. */
export const modelsLoaded = (tr: Transaction) =>
  tr.setMeta(LOADED, true).setMeta("addToHistory", false);

/** The ranges of the new document that a transaction changed; a deletion is an empty range. */
function changedRanges(transactions: readonly Transaction[]): Range[] {
  const out: Range[] = [];
  transactions.forEach((tr, i) => {
    tr.mapping.maps.forEach((map, step) =>
      map.forEach((_from, _to, from, to) => {
        const rest = tr.mapping.slice(step + 1);
        let range: Range = [rest.map(from, -1), rest.map(to, 1)];
        for (const later of transactions.slice(i + 1))
          range = [later.mapping.map(range[0], -1), later.mapping.map(range[1], 1)];
        out.push(range);
      }),
    );
  });
  return out;
}

/** Move the typed ranges through a transaction. Text that nobody typed cuts a range in two. */
function nextRanges(tr: Transaction, before: readonly Range[]): readonly Range[] {
  if (!tr.docChanged) return before;
  const typed = Boolean(tr.getMeta(TYPED));
  let ranges = [...before];
  for (const map of tr.mapping.maps) {
    ranges = ranges.map(([from, to]) => [map.map(from, 1), map.map(to, -1)] as const);
    map.forEach((_from, _to, from, to) => {
      if (from === to) return;
      ranges = ranges.flatMap(([a, b]) => [[a, Math.min(b, from)] as const, [Math.max(a, to), b] as const]);
      if (typed) ranges.push([from, to]);
    });
    ranges = ranges.filter(([from, to]) => from < to).sort((a, b) => a[0] - b[0]);
  }
  const merged: Range[] = [];
  for (const range of ranges) {
    const last = merged.at(-1);
    if (last && range[0] <= last[1]) merged[merged.length - 1] = [last[0], Math.max(last[1], range[1])];
    else merged.push(range);
  }
  return merged;
}

/** Whether a range has one look, no code and only the user's own text, so that one record can cover it. */
function isPlainRun(doc: PMNode, from: number, to: number): boolean {
  const { model_tag: tagType, model_part: part, code } = schema.marks;
  let look: readonly Mark[] | null = null;
  let plain = true;
  doc.nodesBetween(from, to, (node) => {
    if (!node.isInline) return;
    const marks = node.marks.filter((mark) => mark.type !== tagType);
    const same = look === null || (look.length === marks.length && look.every((m, i) => m.eq(marks[i]!)));
    if (!node.isText || !same || marks.some((mark) => mark.type === code || mark.type === part)) plain = false;
    look = marks;
  });
  return plain;
}

/** Drop each record whose text changed, and record each full name that the user just typed. */
function updateRecords(
  transactions: readonly Transaction[],
  state: EditorState,
  models: readonly TaggableModel[],
): Transaction | null {
  if (transactions.some((tr) => tr.getMeta(EXTERNAL))) return null;
  const loaded = transactions.some((tr) => tr.getMeta(LOADED));
  if (!loaded && !transactions.some((tr) => tr.docChanged)) return null;
  // An undo or a redo brings back the records that the text had; it makes no new ones.
  const edited =
    transactions.some((tr) => tr.docChanged) && !transactions.some(isHistoryTransaction);
  const changed = edited ? changedRanges(transactions) : [];
  const typed = typedRanges.getState(state) ?? [];
  const tr = state.tr;
  state.doc.descendants((block, pos) => {
    if (!block.isTextblock) return;
    const first = pos + 1;
    const text = block.textBetween(0, block.content.size, "", "\n");
    const kept: Range[] = [];
    block.forEach((node, offset) => {
      const mark = tagMarkOf(node.marks);
      if (!mark) return;
      const end = offset + node.nodeSize;
      const whole =
        node.text === mark.attrs.text &&
        !block.type.spec.code &&
        isPlainRun(block, offset, end) &&
        tagStands(text, offset, end);
      if (whole) kept.push([offset, end]);
      else tr.removeMark(first + offset, first + end, mark);
    });
    if (block.type.spec.code || (!loaded && !changed.length)) return;
    for (const { start, end, tag } of modelTokens(text, models)) {
      const from = first + start;
      const to = first + end;
      if (!typed.some(([a, b]) => a <= from && b >= to)) continue;
      if (!loaded && !changed.some(([a, b]) => a <= to && b >= from)) continue;
      const over = kept.filter(([a, b]) => a < end && b > start);
      // A record stays when its text stays, also when the list now has another host for the name.
      // Only a longer name replaces it: "GPT 5" goes on to "GPT 5.5".
      if (over.some(([a, b]) => a < start || b > end || b - a === end - start)) continue;
      if (isPlainRun(block, start, end)) tr.addMark(from, to, tagMark(tag, text.slice(start, end)));
    }
  });
  if (!tr.docChanged) return null;
  if (loaded) tr.setMeta("addToHistory", false);
  return tr.removeStoredMark(schema.marks.model_tag);
}

/**
 * Keep the records of tagged models. Text input from the user can make one. A paste, a drop, a
 * restored draft, an undo and a program change cannot. Put it before the input rules, so that it
 * sees each input first.
 *
 * Args:
 *   models: Reads the models that typed text can tag now.
 *
 * Returns:
 *   The plugin, and `stamp`, which the view calls on each transaction before it applies it.
 */
export function tagRecordPlugin(models: () => readonly TaggableModel[]) {
  let typing = false;
  // The browser can insert text that nobody typed, for example from its own menu.
  let inserting = false;
  const plugin = new Plugin<readonly Range[]>({
    key: typedRanges,
    state: { init: () => [], apply: nextRanges },
    appendTransaction: (transactions, _before, state) =>
      updateRecords(transactions, state, models()),
    props: {
      handleTextInput() {
        typing = !inserting;
        queueMicrotask(() => {
          typing = false;
        });
        return false;
      },
      handleDOMEvents: {
        keydown() {
          inserting = false;
          return false;
        },
        beforeinput(_view, event) {
          inserting = /^insertFrom(?!Composition)/.test(event.inputType);
          return false;
        },
      },
    },
  });
  const stamp = (tr: Transaction) => {
    if (typing && tr.docChanged) tr.setMeta(TYPED, true);
    typing = false;
  };
  return { plugin, stamp };
}
