import {
  baseKeymap,
  chainCommands,
  lift,
  newlineInCode,
  setBlockType,
  toggleMark,
  wrapIn,
} from "prosemirror-commands";
import { redo, undo } from "prosemirror-history";
import {
  InputRule,
  inputRules,
  textblockTypeInputRule,
  wrappingInputRule,
} from "prosemirror-inputrules";
import { keymap } from "prosemirror-keymap";
import type { MarkType, Node } from "prosemirror-model";
import { liftListItem, sinkListItem, splitListItem, wrapInList } from "prosemirror-schema-list";
import { Selection, TextSelection, type Command, type EditorState } from "prosemirror-state";

import { endsInMention, schema, withoutRecords } from "./markdown";

const N = schema.nodes;
const M = schema.marks;

/** Tell whether the text of a block up to `to` ends in a mention that starts after the last code, link or tag. */
function inMention(block: Node, to: number): boolean {
  let text = "";
  // The record of a model's text is no format, so it must not split a text or a link.
  withoutRecords(block, "model_part").nodesBetween(0, to, (node, offset) => {
    const end = offset + node.nodeSize;
    // A format starts or ends between two nodes, where the draft has a sign such as "*".
    text += (text && "*") + block.textBetween(offset, Math.min(to, end));
    if (
      end <= to &&
      node.marks.some(({ type }) => type === M.code || type === M.link || type === M.model_tag)
    )
      text = "";
  });
  // The reader takes no mention after a sign such as "(". A path typed there stays as typed, with escapes.
  return endsInMention(text, /[^\p{L}\p{N}_/]/u);
}

/**
 * Turn `<open>text<close>` into marked text when the closing delimiter is typed.
 *
 * Args:
 *   pattern: ends at the closing delimiter. Group 1 is the character before the
 *     opener (or empty), group 2 the delimited run, group 3 the inner text.
 *   type: the mark to apply.
 *
 * Returns:
 *   An input rule that skips escaped openers, code spans, blank text and the signs of a mention's path.
 */
function markRule(pattern: RegExp, type: MarkType): InputRule {
  return new InputRule(pattern, (state, match, start, end) => {
    const [, pre = "", all = "", inner = ""] = match;
    if (!inner.trim() || /^\s|\s$/.test(inner)) return null;
    const $from = state.doc.resolve(start);
    if ($from.parent.type.spec.code) return null;
    if (state.doc.rangeHasMark(start, end, M.code)) return null;
    const before = $from.parent.textBetween(0, $from.parentOffset) + pre;
    if (/(^|[^\\])(\\\\)*\\$/.test(before)) return null;
    // A star or a tilde can close a format after a mention. A `_` there is a part of the path.
    const from = start + pre.length;
    if (type !== M.code && inMention($from.parent, from - $from.start())) return null;
    if (all.startsWith("_") && inMention($from.parent, end - $from.start())) return null;
    const contentFrom = from + (all.length - inner.length) / 2;
    // Only the delimiters go away: the text between them keeps its own marks and its tagged models.
    const tr = state.tr.delete(contentFrom + inner.length, end).delete(from, contentFrom);
    return tr.addMark(from, from + inner.length, type.create()).removeStoredMark(type);
  });
}

// Bold before italic and `~~` before `~`, so the longer delimiter wins.
const MARK_RULES = [
  markRule(/(^|[^*\\])(\*\*([^*]+)\*\*)$/, M.strong),
  markRule(/(^|[^_\w\\])(__([^_]+)__)$/, M.strong),
  markRule(/(^|[^*\\])(\*([^*]+)\*)$/, M.em),
  markRule(/(^|[^_\w\\])(_([^_]+)_)$/, M.em),
  markRule(/(^|[^~\\])(~~([^~]+)~~)$/, M.strike),
  markRule(/(^|[^~\\])(~([^~]+)~)$/, M.strike),
  markRule(/(^|[^`\\])(`([^`]+)`)$/, M.code),
];

const BLOCK_RULES = [
  wrappingInputRule(/^\s*>\s$/, N.blockquote),
  textblockTypeInputRule(/^(#{1,6})\s$/, N.heading, (m) => ({ level: m[1]!.length })),
  wrappingInputRule(/^\s*([-+*])\s$/, N.bullet_list),
  wrappingInputRule(
    /^(\d+)[.)]\s$/,
    N.ordered_list,
    (m) => ({ order: Number(m[1]) }),
    (m, node) => node.childCount + node.attrs.order === Number(m[1]),
  ),
  new InputRule(/^\[([ xX])\] $/, (state, match, start, end) => {
    const $from = state.doc.resolve(start);
    const item = $from.node(-1);
    if (item?.type !== N.list_item || item.attrs.checked !== null) return null;
    if ($from.parent.type !== N.paragraph || $from.index(-1)) return null;
    return state.tr
      .delete(start, end)
      .setNodeMarkup($from.before(-1), null, { checked: match[1] !== " " });
  }),
  textblockTypeInputRule(/^```([\w+#.-]*)\s$/, N.code_block, (m) => ({ params: m[1] ?? "" })),
];

/** The Markdown shortcuts that turn typed syntax into formatting. */
export function markdownInputRules() {
  return inputRules({ rules: [...MARK_RULES, ...BLOCK_RULES] });
}

const HR_LINE = /^(---|\*\*\*|___)$/;
const FENCE_LINE = /^```([\w+#.-]*)$/;

/** Tell whether the cursor sits in a list item. */
function inList(state: EditorState): boolean {
  const { $from } = state.selection;
  for (let d = $from.depth; d > 0; d--) if ($from.node(d).type === N.list_item) return true;
  return false;
}

/** Tell whether Enter edits the document here instead of sending the draft. */
export function enterIsEditing(state: EditorState): boolean {
  const { $from } = state.selection;
  if ($from.parent.type === N.code_block) return true;
  if (inList(state)) return true;
  const line = $from.parent.textContent;
  return HR_LINE.test(line) || FENCE_LINE.test(line);
}

/** Replace a `---` paragraph with a horizontal rule and a new paragraph. */
const hrOnEnter: Command = (state, dispatch) => {
  const { $from, empty } = state.selection;
  if (!empty || $from.parent.type !== N.paragraph || !HR_LINE.test($from.parent.textContent))
    return false;
  if (dispatch) {
    const start = $from.before();
    const tr = state.tr.replaceWith(start, $from.after(), [
      N.horizontal_rule.create(),
      N.paragraph.create(),
    ]);
    dispatch(tr.setSelection(TextSelection.create(tr.doc, start + 2)).scrollIntoView());
  }
  return true;
};

/** Turn a ```` ```lang ```` paragraph into an empty code block. */
const fenceOnEnter: Command = (state, dispatch) => {
  const { $from, empty } = state.selection;
  const fence = FENCE_LINE.exec($from.parent.textContent);
  if (!empty || $from.parent.type !== N.paragraph || !fence) return false;
  if (dispatch) {
    const tr = state.tr.delete($from.start(), $from.end());
    tr.setBlockType($from.start(), $from.start(), N.code_block, { params: fence[1] ?? "" });
    dispatch(tr.scrollIntoView());
  }
  return true;
};

/** Toggle a block quote around the current block. */
const toggleQuote: Command = (state, dispatch) => {
  const { $from } = state.selection;
  for (let d = $from.depth; d > 0; d--)
    if ($from.node(d).type === N.blockquote) return lift(state, dispatch);
  return wrapIn(N.blockquote)(state, dispatch);
};

/**
 * Step the heading level of the current heading.
 *
 * Args:
 *   delta: +1 for a smaller heading, -1 for a larger one.
 *
 * Returns:
 *   A command that only acts inside a heading.
 */
function stepHeading(delta: number): Command {
  return (state, dispatch) => {
    const { $from } = state.selection;
    if ($from.parent.type !== N.heading) return false;
    const level = Math.min(6, Math.max(1, Number($from.parent.attrs.level) + delta));
    return setBlockType(N.heading, { level })(state, dispatch);
  };
}

/** Insert a line break, or a newline inside code. */
export const insertBreak: Command = (state, dispatch) => {
  if (state.selection.$from.parent.type.spec.code) return newlineInCode(state, dispatch);
  dispatch?.(state.tr.replaceSelectionWith(N.hard_break.create()).scrollIntoView());
  return true;
};

/** At the start of a block, undo its formatting before joining blocks. */
const backspaceAtStart: Command = (state, dispatch) => {
  const { $from, empty } = state.selection;
  if (!empty || $from.parentOffset > 0) return false;
  const parent = $from.parent;
  if (parent.type === N.code_block || parent.type === N.heading)
    return setBlockType(N.paragraph)(state, dispatch);
  if (inList(state)) return liftListItem(N.list_item)(state, dispatch);
  for (let d = $from.depth; d > 0; d--)
    if ($from.node(d).type === N.blockquote) return lift(state, dispatch);
  return false;
};

/**
 * Leave a code block at the document edge with an arrow key.
 *
 * Args:
 *   dir: -1 for ArrowUp, 1 for ArrowDown.
 *
 * Returns:
 *   A command that adds a paragraph outside the block when none exists there.
 */
function leaveCode(dir: -1 | 1): Command {
  return (state, dispatch, view) => {
    const { $from, empty } = state.selection;
    if (!empty || $from.parent.type !== N.code_block) return false;
    if (view && !view.endOfTextblock(dir < 0 ? "up" : "down")) return false;
    const pos = dir < 0 ? $from.before() : $from.after();
    const atEdge = dir < 0 ? pos === 0 : pos === state.doc.content.size;
    if (!atEdge) return false;
    if (dispatch) {
      const tr = state.tr.insert(pos, N.paragraph.create());
      dispatch(tr.setSelection(Selection.near(tr.doc.resolve(dir < 0 ? 1 : pos + 1))));
    }
    return true;
  };
}

/** Split the list item. The item after a done task is an open one. */
const splitItem: Command = (state, dispatch) =>
  splitListItem(N.list_item)(
    state,
    dispatch &&
      ((tr) => {
        const { $from } = tr.selection;
        const item = $from.node(-1);
        if (item?.type === N.list_item && item.attrs.checked)
          tr.setNodeMarkup($from.before(-1), null, { checked: false });
        dispatch(tr);
      }),
  );

const headingKeys: Record<string, Command> = {};
for (let level = 1; level <= 6; level++) {
  headingKeys[`Shift-Mod-${level}`] = setBlockType(N.heading, { level });
  if (level <= 3) headingKeys[`Alt-Mod-${level}`] = setBlockType(N.heading, { level });
}

/** The keys of a draft that shows its source: each new line is a line break, and no key adds a format. */
export function sourceKeymaps() {
  return [
    keymap({
      "Mod-z": undo,
      "Shift-Mod-z": redo,
      "Mod-y": redo,
      Enter: insertBreak,
      "Shift-Enter": insertBreak,
      "Alt-Enter": insertBreak,
    }),
    keymap(baseKeymap),
  ];
}

/** The formatting keys, then the base editing keys. */
export function markdownKeymaps() {
  const bullet = wrapInList(N.bullet_list);
  const ordered = wrapInList(N.ordered_list);
  return [
    keymap({
      "Mod-z": undo,
      "Shift-Mod-z": redo,
      "Mod-y": redo,
      "Mod-b": toggleMark(M.strong),
      "Mod-i": toggleMark(M.em),
      "Mod-Shift-x": toggleMark(M.strike),
      "Ctrl-`": toggleMark(M.code),
      "Mod->": toggleQuote,
      "Shift-Mod-.": toggleQuote,
      ...headingKeys,
      "Shift-Mod-8": bullet,
      "Alt-Mod-5": bullet,
      "Shift-Mod-7": ordered,
      "Alt-Mod-4": ordered,
      Enter: chainCommands(hrOnEnter, fenceOnEnter, newlineInCode, splitItem),
      "Shift-Enter": insertBreak,
      "Alt-Enter": insertBreak,
      Tab: chainCommands(sinkListItem(N.list_item), stepHeading(1)),
      "Shift-Tab": chainCommands(liftListItem(N.list_item), stepHeading(-1)),
      Backspace: backspaceAtStart,
      ArrowUp: leaveCode(-1),
      ArrowDown: leaveCode(1),
    }),
    keymap(baseKeymap),
  ];
}
