"use client";

import * as React from "react";
import { createRoot } from "react-dom/client";
import { closeHistory, history } from "prosemirror-history";
import { Fragment, Slice, type Mark, type Node as PMNode } from "prosemirror-model";
import { liftListItem, wrapInList } from "prosemirror-schema-list";
import { setBlockType, toggleMark } from "prosemirror-commands";
import {
  EditorState,
  Plugin,
  Selection,
  TextSelection,
  type Command,
  type Transaction,
} from "prosemirror-state";
import { Decoration, DecorationSet, EditorView, type NodeView } from "prosemirror-view";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import {
  ArrowSquareOut,
  CaretDown,
  LinkBreak,
  LinkSimple,
  ListBullets,
  ListNumbers,
  PencilSimple,
  TextB,
  TextHOne,
  TextHThree,
  TextHTwo,
  TextItalic,
  TextT,
  type Icon,
} from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import { ModelTagLogo } from "../model-tag-token";
import { modelTagKey, sameTags, type TaggableModel } from "../model-tags";
import { NO_PARTS, sameParts, type ModelParts } from "../model-parts";
import type { ModelTag } from "../types";
import {
  normalizeLink,
  parseDraft,
  parseMarkdown,
  schema,
  serializeMarkdown,
  serializeTagged,
  withoutRecords,
} from "./markdown";
import { parseSource, serializeSource, sourceSlice } from "./plain";
import { markdownInputRules, markdownKeymaps, sourceKeymaps } from "./rules";
import { EXTERNAL, docModelTokens, modelsLoaded, tagRecordPlugin } from "./tag-records";
import { findSkillMentions } from "../skill-mentions";
import { shakeField } from "@/shared/ui/field-error";
import { TooltipButton } from "@/shared/ui/tooltip-button";

const N = schema.nodes;
const M = schema.marks;
const REPAINT = "rich-markdown-repaint";
const MENTION = /(?<=^|\s)@[^\s@]+/g;
// A picked command or skill, as a tinted token like Claude Code's composer. The text is not
// text-primary: on a tint of its own color it is below 4.5:1.
const TOKEN = "bg-primary/15 text-foreground";
// A skill token is two pieces: the icon widget (left half) and the name (right half).
const SKILL_NAME =
  "bg-primary/15 text-foreground pe-0.5 data-[skill-hover]:bg-primary/25";
// Phosphor BookOpenText, bold weight: the icon of the Skills section in the `@` menu.
const BOOK_PATH =
  "M232,44H160a43.86,43.86,0,0,0-32,13.85A43.86,43.86,0,0,0,96,44H24A12,12,0,0,0,12,56V200a12,12,0,0,0,12,12H96a20,20,0,0,1,20,20,12,12,0,0,0,24,0,20,20,0,0,1,20-20h72a12,12,0,0,0,12-12V56A12,12,0,0,0,232,44ZM96,188H36V68H96a20,20,0,0,1,20,20V192.81A43.79,43.79,0,0,0,96,188Zm124,0H160a43.71,43.71,0,0,0-20,4.83V88a20,20,0,0,1,20-20h60ZM164,96h32a12,12,0,0,1,0,24H164a12,12,0,0,1,0-24Zm44,52a12,12,0,0,1-12,12H164a12,12,0,0,1,0-24h32A12,12,0,0,1,208,148Z";

// A model tag has the look of a skill: the logo widget, the name, and a lighter effort at the end.
const MODEL_PIECE = "bg-primary/15 text-foreground data-[skill-hover]:bg-primary/25";
const MODEL_EFFORT =
  "bg-primary/15 text-muted-foreground pe-0.5 data-[skill-hover]:bg-primary/25";
const logoRoots = new WeakMap<globalThis.Node, ReturnType<typeof createRoot>>();

/** Build the logo that replaces the "@" of a tagged model; `data` ties it to the name piece. */
function modelIcon(value: string, data: Record<string, string>): HTMLElement {
  const box = document.createElement("span");
  box.className =
    "cursor-text bg-primary/15 text-foreground ps-0.5 data-[skill-hover]:bg-primary/25";
  box.setAttribute("aria-hidden", "true");
  for (const [name, text] of Object.entries(data)) box.setAttribute(name, text);
  box.dataset.modelIcon = "";
  const root = createRoot(box);
  root.render(<ModelTagLogo value={value} />);
  logoRoots.set(box, root);
  return box;
}

/** Drop a logo after the view removes it. React refuses an unmount while it renders. */
function dropModelIcon(node: globalThis.Node) {
  queueMicrotask(() => logoRoots.get(node)?.unmount());
}

/** Build the book icon that replaces the `$` of a picked skill; `at` ties it to the name piece. */
function skillIcon(name: string, at: number): HTMLElement {
  const box = document.createElement("span");
  box.className =
    "cursor-text bg-primary/15 text-foreground ps-0.5 data-[skill-hover]:bg-primary/25";
  box.setAttribute("aria-hidden", "true");
  box.dataset.skillIcon = "";
  box.dataset.skillName = name;
  box.dataset.skillAt = String(at);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 256 256");
  svg.setAttribute("fill", "currentColor");
  svg.setAttribute("class", "inline size-[1em] me-0.5 align-[-0.125em]");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", BOOK_PATH);
  svg.append(path);
  box.append(svg);
  return box;
}

/** What the host paints as tokens: the slash command at the start, `@path` mentions, `$skill` picks and `@model` tags. */
export interface EditorPaint {
  slashLength: number;
  mentions: boolean;
  /** Installed skill names; only these `$name` tokens get the token style. */
  skills: readonly string[];
  /** Models that the user can tag by typing `@name` or `@name effort`. Keep one array while the list is the same. */
  models: readonly TaggableModel[];
}

export interface RichEditorHandle {
  view: EditorView | null;
  focus: () => void;
}

/** What an editor had when it closed. Markdown cannot hold all of it, such as blank lines. */
export interface KeptDocument {
  /** The document and cursor, with the Undo history and the ranges that the user typed. */
  state: EditorState;
  /** The draft that the document wrote. A different draft came from outside and replaces it. */
  text: string;
  tags: readonly ModelTag[];
  parts: ModelParts;
  /** Whether the first list of models arrived. */
  modelsSeen: boolean;
  /** Whether the document is the Markdown source, not the formatted text. */
  source?: boolean;
}

/**
 * The plugins of a kept state: the two whose data it carries, tied to no editor. The plugins of
 * an editor hold its view, so a state with them would keep each closed editor in memory.
 */
const KEPT_PLUGINS = [tagRecordPlugin(() => []).plugin, history()];

const isBlank = (doc: PMNode) =>
  doc.textContent === "" && doc.childCount === 1 && doc.firstChild?.type === N.paragraph;

interface RichMarkdownEditorProps {
  /** The draft as Markdown. */
  value: string;
  /** The tagged models in `value`. Without it, a changed `value` has none. Text alone tags nothing. */
  tags?: readonly ModelTag[];
  /** The places in `value` that the user did not write. Without it, a changed `value` has none. */
  parts?: ModelParts;
  onChange: (text: string, tags: ModelTag[], parts: ModelParts) => void;
  /** Show the Markdown source, with no format. A change needs a new editor, so give it in the `key` too. */
  source?: boolean;
  /** What to open with. Without it, `value` is parsed. */
  kept?: KeptDocument;
  /** Gets what to keep when the editor closes. */
  onClose?: (kept: KeptDocument) => void;
  /** Runs before the editor's own keys; true means the host handled the key. */
  onKeyDown?: (event: KeyboardEvent, view: EditorView) => boolean;
  /** Runs before the editor's own paste; true means the host handled it. */
  onPaste?: (event: ClipboardEvent, view: EditorView) => boolean;
  /** Runs after each change of the document or the selection. */
  onSelectionChange?: (view: EditorView) => void;
  onFocus?: () => void;
  onBlur?: () => void;
  placeholder?: string;
  disabled?: boolean;
  paint?: EditorPaint;
  /** ARIA and data attributes for the editable element. */
  attributes?: Record<string, string | undefined>;
  /** Classes for the editable element: padding, height cap and scroll. */
  className?: string;
  /** Classes for the box around the editable element and its popups. */
  wrapperClassName?: string;
  /** Drawn over the editable element, such as the next-message suggestion. */
  children?: React.ReactNode;
  handleRef?: React.Ref<RichEditorHandle>;
}

/** Paint the slash command, `@path` mentions, `$skill` picks and `@model` tags without changing the text. */
function paintPlugin(paintRef: React.RefObject<EditorPaint | undefined>) {
  return new Plugin({
    props: {
      decorations(state) {
        const paint = paintRef.current;
        const decos: Decoration[] = [];
        const first = state.doc.firstChild;
        if (paint && paint.slashLength > 0 && first?.isTextblock)
          decos.push(
            Decoration.inline(1, 1 + Math.min(paint.slashLength, first.content.size), {
              class: TOKEN,
            }),
          );
        const skills = paint?.skills ?? [];
        const tags = docModelTokens(state.doc);
        tags.forEach(({ from, nameEnd, to, tag }, index) => {
          // The number of the tag, not its position: a position would redraw the logo on every
          // key typed before it.
          const data = { "data-skill-name": modelTagKey(tag), "data-skill-at": `model-${index}` };
          // The logo stands in for the "@"; the text keeps `@name` for the request and a copy.
          decos.push(
            Decoration.widget(from, () => modelIcon(tag.value, data), {
              key: `model-icon:${Object.values(data).join(":")}`,
              side: -1,
              ignoreSelection: true,
              destroy: dropModelIcon,
            }),
            Decoration.inline(from, from + 1, { class: "text-[length:0px]" }),
            Decoration.inline(from + 1, nameEnd, {
              class: to > nameEnd ? MODEL_PIECE : SKILL_NAME,
              ...data,
            }),
          );
          if (to > nameEnd)
            decos.push(Decoration.inline(nameEnd, to, { class: MODEL_EFFORT, ...data }));
        });
        if (paint?.mentions || skills.length)
          // The record of a model's text must not split a word, or its second half looks like a name.
          withoutRecords(state.doc, "model_part").descendants((node, pos, parent) => {
            if (!node.isText || node.marks.some((m) => m.type === M.code)) return;
            // A name that the user did not write does nothing, so it gets no token.
            const own = (from: number, to: number) => !state.doc.rangeHasMark(from, to, M.model_part);
            if (paint?.mentions)
              for (const m of node.text!.matchAll(MENTION))
                if (
                  !tags.some((tag) => tag.from === pos + m.index) &&
                  own(pos + m.index, pos + m.index + m[0].length)
                )
                  decos.push(
                    Decoration.inline(pos + m.index, pos + m.index + m[0].length, {
                      class: "text-primary",
                    }),
                  );
            // The backend loads no skill for a `$name` in code or in a link.
            if (parent?.type.spec.code || node.marks.some((m) => m.type === M.link)) return;
            const start = state.doc.resolve(pos).start();
            const code = parent?.type === N.paragraph ? indentedCode(parent, start === 1) : [];
            for (const { name, index } of findSkillMentions(node.text!, skills)) {
              const at = pos + index;
              if (!own(at, at + 1 + name.length)) continue;
              if (code.some(([from, to]) => at >= start + from && at < start + to)) continue;
              // The book icon stands in for the "$"; the text keeps `$name` for the backend.
              // `data-skill-*` lets the composer find the token for its hover card.
              decos.push(
                Decoration.widget(at, () => skillIcon(name, at), {
                  key: `skill-icon:${name}:${at}`,
                  side: -1,
                  ignoreSelection: true,
                }),
                Decoration.inline(at, at + 1, { class: "text-[length:0px]" }),
                Decoration.inline(at + 1, at + 1 + name.length, {
                  class: SKILL_NAME,
                  "data-skill-name": name,
                  "data-skill-at": String(at),
                }),
              );
            }
          });
        return DecorationSet.create(state.doc, decos);
      },
    },
  });
}

/**
 * The places in a paragraph that the sent message shows as indented code. The draft keeps an indent as
 * typed spaces, but Markdown reads four of them after an empty line as code. The send trims the message,
 * so its first line (`first`) has no indent.
 */
function indentedCode(paragraph: PMNode, first: boolean): Array<[number, number]> {
  const found: Array<[number, number]> = [];
  let at = 0;
  let canStart = true;
  let trimmed = first;
  for (const line of paragraph.textBetween(0, paragraph.content.size, "", "\n").split("\n")) {
    if (!line.trim()) canStart = true;
    else {
      canStart = canStart && !trimmed && /^(?: {4}| {0,3}\t)/.test(line);
      trimmed = false;
      if (canStart) found.push([at, at + line.length]);
    }
    at += line.length + 1;
  }
  return found;
}

/** Read pasted plain text as Markdown, except inside code or on a plain paste. */
function parseClipboardText(text: string, $context: { parent: PMNode }, plain: boolean): Slice {
  if ($context.parent.type.spec.code) return new Slice(Fragment.from(schema.text(text)), 0, 0);
  if (plain) {
    const parts: PMNode[] = [];
    text.split(/\r?\n/).forEach((line, i) => {
      if (i) parts.push(N.hard_break.create());
      if (line) parts.push(schema.text(line));
    });
    return Slice.maxOpen(Fragment.from(N.paragraph.create(null, parts)));
  }
  return Slice.maxOpen(parseMarkdown(text).content);
}

/** Copy a selection as Markdown, as the draft would send it. */
function clipboardMarkdown(slice: Slice): string {
  const doc = schema.topNodeType.createAndFill(null, slice.content);
  return doc
    ? serializeMarkdown(doc)
    : slice.content.textBetween(0, slice.content.size, "\n\n", "\n");
}

/** Draw a task with its checkbox. A list item that is no task keeps the view of the schema. */
function taskView(node: PMNode, view: EditorView, getPos: () => number | undefined): NodeView {
  // ProseMirror draws a node itself when its view is empty.
  if (node.attrs.checked === null) return null as unknown as NodeView;
  const dom = document.createElement("li");
  dom.dataset.checked = String(node.attrs.checked);
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = node.attrs.checked;
  box.contentEditable = "false";
  box.setAttribute("aria-label", msg("agent.format.task_done"));
  box.addEventListener("change", () => {
    const pos = getPos();
    if (!view.editable || pos === undefined) box.checked = node.attrs.checked;
    else view.dispatch(view.state.tr.setNodeMarkup(pos, null, { checked: box.checked }));
  });
  const contentDOM = document.createElement("div");
  dom.append(box, contentDOM);
  return { dom, contentDOM, stopEvent: (event) => event.target === box };
}

/** The range of the link mark around a position, or null outside a link. */
function linkAt(state: EditorState): { from: number; to: number; mark: Mark } | null {
  const { $from, empty } = state.selection;
  if (!empty) return null;
  const mark =
    $from.marks().find((m) => m.type === M.link) ??
    $from.nodeAfter?.marks.find((m) => m.type === M.link);
  if (!mark) return null;
  const parent = $from.parent;
  const start = $from.start();
  let from = -1;
  let to = -1;
  let pos = start;
  for (let i = 0; i < parent.childCount; i++) {
    const child = parent.child(i);
    const end = pos + child.nodeSize;
    if (mark.isInSet(child.marks)) {
      if (from < 0) from = pos;
      to = end;
    } else if (from >= 0 && to < $from.pos) {
      from = -1;
    } else if (from >= 0) break;
    pos = end;
  }
  return from >= 0 && from <= $from.pos && to >= $from.pos ? { from, to, mark } : null;
}

/** Tell whether the cursor sits in a list of the given type. */
function listType(state: EditorState): "ordered" | "bullet" | null {
  const { $from } = state.selection;
  for (let d = $from.depth; d > 0; d--) {
    const type = $from.node(d).type;
    if (type === N.ordered_list) return "ordered";
    if (type === N.bullet_list) return "bullet";
  }
  return null;
}

type BlockStyle = "text" | "h1" | "h2" | "h3" | "ordered" | "bullet";

/** The style the "Text styles" menu shows for the block at the cursor. */
function blockStyle(state: EditorState): BlockStyle {
  const list = listType(state);
  if (list) return list;
  const parent = state.selection.$from.parent;
  if (parent.type === N.heading) {
    const level = Number(parent.attrs.level);
    if (level === 1) return "h1";
    if (level === 2) return "h2";
    return "h3";
  }
  return "text";
}

/** Lift the cursor's block out of every list around it. */
const liftOutOfLists: Command = (state, dispatch, view) => {
  if (!listType(state)) return false;
  let current = state;
  let lifted = false;
  while (listType(current)) {
    let next: Transaction | null = null;
    if (!liftListItem(N.list_item)(current, (tr) => (next = tr))) break;
    current = current.apply(next!);
    lifted = true;
    if (dispatch) dispatch(next!);
    if (view) current = view.state;
  }
  return lifted;
};

/**
 * Apply a "Text styles" choice to the block at the cursor.
 *
 * Args:
 *   view: the editor.
 *   style: the chosen style.
 */
function applyStyle(view: EditorView, style: BlockStyle) {
  if (style === "ordered" || style === "bullet") {
    const want = style === "ordered" ? N.ordered_list : N.bullet_list;
    if (listType(view.state) === style) return;
    liftOutOfLists(view.state, view.dispatch, view);
    setBlockType(N.paragraph)(view.state, view.dispatch);
    wrapInList(want)(view.state, view.dispatch);
    return;
  }
  liftOutOfLists(view.state, view.dispatch, view);
  const level = style === "h1" ? 1 : style === "h2" ? 2 : style === "h3" ? 3 : 0;
  setBlockType(level ? N.heading : N.paragraph, level ? { level } : {})(view.state, view.dispatch);
}

/** Tell whether a mark covers the whole selection. */
function markActive(state: EditorState, type: (typeof M)[keyof typeof M]): boolean {
  const { from, to, empty, $from } = state.selection;
  if (empty) return Boolean(type.isInSet(state.storedMarks ?? $from.marks()));
  let all = true;
  let any = false;
  state.doc.nodesBetween(from, to, (node) => {
    if (!node.isText) return;
    any = true;
    if (!type.isInSet(node.marks)) all = false;
  });
  return any && all;
}

const STYLE_LABEL: Record<BlockStyle, () => string> = {
  text: () => msg("agent.format.text"),
  h1: () => msg("agent.format.heading_1"),
  h2: () => msg("agent.format.heading_2"),
  h3: () => msg("agent.format.heading_3"),
  ordered: () => msg("agent.format.numbered"),
  bullet: () => msg("agent.format.bulleted"),
};
const STYLES: BlockStyle[] = ["text", "h1", "h2", "h3", "ordered", "bullet"];
const STYLE_ICON: Record<BlockStyle, Icon> = {
  text: TextT,
  h1: TextHOne,
  h2: TextHTwo,
  h3: TextHThree,
  ordered: ListNumbers,
  bullet: ListBullets,
};

const POPUP = cn(
  "rich-md-popup absolute z-30 flex items-center gap-0.5 rounded-xl border border-border/70 bg-popover p-1 text-popover-foreground shadow-[var(--shadow-float)]",
  "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:zoom-in-95 motion-safe:duration-150",
);
const TOOL = cn(
  "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 inline-flex h-7 min-w-7 shrink-0 items-center justify-center gap-1 rounded-lg px-1.5 text-xs text-muted-foreground transition-colors duration-150 ease-out motion-reduce:transition-none",
  "hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
  "aria-pressed:bg-accent aria-pressed:text-foreground any-pointer-coarse:h-11 any-pointer-coarse:min-w-11",
);

/** Keep the editor's selection when a popup button is pressed. */
const keepSelection = (e: React.MouseEvent) => e.preventDefault();

/** The link field that the toolbar and the link popover share. */
function LinkField({
  initial,
  allowMail,
  onApply,
  onCancel,
}: {
  initial: string;
  allowMail: boolean;
  onApply: (href: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = React.useState(initial);
  const [error, setError] = React.useState(false);
  const errorId = React.useId();
  const inputRef = React.useRef<HTMLInputElement>(null);
  const apply = () => {
    const href = normalizeLink(text, allowMail);
    if (!href) {
      setError(true);
      inputRef.current?.focus();
      shakeField(inputRef.current);
      return;
    }
    onApply(href);
  };
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1">
        <input
          ref={inputRef}
          // The field opens from a click on Link, so it takes focus at once.
          autoFocus
          dir="ltr"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setError(false);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              apply();
            } else if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              onCancel();
            }
          }}
          placeholder={msg("agent.format.link_placeholder")}
          aria-label={msg("agent.format.link")}
          aria-invalid={error || undefined}
          aria-describedby={error ? errorId : undefined}
          className="h-7 w-56 min-w-0 rounded-lg border border-border bg-background px-2 text-xs outline-none focus-visible:border-primary-fill aria-invalid:border-destructive any-pointer-coarse:h-11"
        />
        <button type="button" onClick={apply} className={cn(TOOL, "text-foreground")}>
          {msg("agent.format.apply")}
        </button>
      </div>
      {error && (
        <p id={errorId} role="alert" className="px-1 text-xs text-destructive">
          {allowMail ? msg("agent.format.link_invalid_mail") : msg("agent.format.link_invalid")}
        </p>
      )}
    </div>
  );
}

/**
 * A Markdown draft field in the Codex style: typed Markdown turns into
 * formatting as it is typed, a selection shows a format toolbar, and the
 * cursor in a link shows a link popover. The host still gets Markdown text.
 */
export function RichMarkdownEditor({
  value,
  tags,
  parts,
  onChange,
  source = false,
  kept: keptDocument,
  onClose,
  onKeyDown,
  onPaste,
  onSelectionChange,
  onFocus,
  onBlur,
  placeholder,
  disabled,
  paint,
  attributes,
  className,
  wrapperClassName,
  children,
  handleRef,
}: RichMarkdownEditorProps) {
  // A document of the other form cannot open here, so the draft's text does.
  const kept = Boolean(keptDocument?.source) === source ? keptDocument : undefined;
  const parse = source ? parseSource : parseDraft;
  const write = source ? serializeSource : serializeTagged;
  const hostRef = React.useRef<HTMLDivElement>(null);
  const viewRef = React.useRef<EditorView | null>(null);
  const wrapperRef = React.useRef<HTMLDivElement>(null);
  // The view and its state live in React state too, so the toolbar renders from them.
  const [view, setView] = React.useState<EditorView | null>(null);
  const [state, setState] = React.useState<EditorState | null>(null);
  // The latest props, so the editor's plugins never call a stale handler.
  const props = React.useRef({
    onChange,
    onClose,
    onKeyDown,
    onPaste,
    onSelectionChange,
    onFocus,
    onBlur,
  });
  React.useLayoutEffect(() => {
    props.current = { onChange, onClose, onKeyDown, onPaste, onSelectionChange, onFocus, onBlur };
  });
  const paintRef = React.useRef(paint);
  // Only the first list of models tags what stands in the text; a later one could change its host.
  const modelsSeen = React.useRef(false);
  // The text, tags and parts this editor last sent to the host; a different value came from outside.
  const emitted = React.useRef<Pick<KeptDocument, "text" | "tags" | "parts">>({
    text: value,
    tags: tags ?? [],
    parts: parts ?? NO_PARTS,
  });
  const [focused, setFocused] = React.useState(false);
  const [popupFocus, setPopupFocus] = React.useState(false);
  const [stylesOpen, setStylesOpen] = React.useState(false);
  const [linkEdit, setLinkEdit] = React.useState<"toolbar" | "popover" | null>(null);
  const [empty, setEmpty] = React.useState(!value);

  React.useImperativeHandle(handleRef, () => ({
    get view() {
      return viewRef.current;
    },
    focus: () => viewRef.current?.focus(),
  }));

  React.useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const records = tagRecordPlugin(() => paintRef.current?.models ?? []);
    const plugins = [
      records.plugin,
      new Plugin({
        props: {
          handleKeyDown: (v, e) => {
            if (v.composing || e.isComposing || e.keyCode === 229) return false;
            return props.current.onKeyDown?.(e, v) ?? false;
          },
          handlePaste: (v, e) => {
            if (props.current.onPaste?.(e, v)) return true;
            const text = e.clipboardData?.getData("text/plain") ?? "";
            if (source) {
              // The page can offer HTML too; the source wants the text as it is written.
              if (!text) return false;
              v.dispatch(v.state.tr.replaceSelection(sourceSlice(text)).setMeta("paste", true).scrollIntoView());
              return true;
            }
            const { from, to, empty: none } = v.state.selection;
            const href = /^https?:\/\/\S+$/i.test(text.trim()) ? normalizeLink(text) : null;
            if (none || !href || v.state.selection.$from.parent.type.spec.code) return false;
            v.dispatch(v.state.tr.addMark(from, to, M.link.create({ href })));
            return true;
          },
          handleDOMEvents: {
            focus: () => {
              setFocused(true);
              props.current.onFocus?.();
              return false;
            },
            blur: () => {
              setFocused(false);
              props.current.onBlur?.();
              return false;
            },
          },
          ...(source
            ? {
                transformPasted: sourceSlice,
                clipboardTextSerializer: (slice: Slice) =>
                  slice.content.textBetween(0, slice.content.size, "\n", "\n"),
              }
            : { clipboardTextParser: parseClipboardText, clipboardTextSerializer: clipboardMarkdown }),
        },
      }),
      ...(source ? sourceKeymaps() : [markdownInputRules(), ...markdownKeymaps()]),
      history(),
      paintPlugin(paintRef),
    ];
    // Strict Mode mounts two times, so each mount sets these again to match its own state.
    modelsSeen.current = kept?.modelsSeen ?? false;
    emitted.current = kept
      ? { text: kept.text, tags: kept.tags, parts: kept.parts }
      : { text: value, tags: tags ?? [], parts: parts ?? NO_PARTS };
    let state: EditorState;
    if (kept) {
      // Only the Undo history and the typed ranges have a key, so all other plugins start new.
      state = kept.state.reconfigure({ plugins });
      // The new view counts its compositions from the start, so none may join an old Undo step.
      state = state.apply(closeHistory(state.tr));
    } else {
      const doc = parse(value, tags, parts);
      state = EditorState.create({ doc, selection: Selection.atEnd(doc), plugins });
    }
    setEmpty(isBlank(state.doc));
    const view = new EditorView(host, {
      state,
      nodeViews: { list_item: taskView },
      dispatchTransaction(tr) {
        records.stamp(tr);
        const { state: next, transactions } = view.state.applyTransaction(tr);
        view.updateState(next);
        // The first list of models can tag typed names with no change of the text.
        const docChanged = transactions.some((one) => one.docChanged);
        if (docChanged) {
          setEmpty(isBlank(next.doc));
          if (!tr.getMeta(EXTERNAL)) {
            const sent = write(next.doc);
            emitted.current = sent;
            props.current.onChange(sent.text, sent.tags, sent.parts);
          }
        }
        if (docChanged || tr.selectionSet) props.current.onSelectionChange?.(view);
        setState(next);
      },
    });
    viewRef.current = view;
    setView(view);
    setState(view.state);
    // Tests and devtools reach the view from its element, as Tiptap does.
    (view.dom as HTMLElement & { pmView?: EditorView }).pmView = view;
    return () => {
      const state = view.state.reconfigure({ plugins: KEPT_PLUGINS });
      props.current.onClose?.({ state, ...emitted.current, modelsSeen: modelsSeen.current, source });
      view.destroy();
      viewRef.current = null;
      setView(null);
    };
    // The view mounts once; later props reach it through refs and effects.
  }, []);

  // A value set from outside (a send clears it, history recalls a message)
  // replaces the document and puts the cursor at the end.
  React.useLayoutEffect(() => {
    const view = viewRef.current;
    const last = emitted.current;
    if (
      !view ||
      (value === last.text &&
        (!tags || sameTags(tags, last.tags)) &&
        (!parts || sameParts(parts, last.parts)))
    )
      return;
    emitted.current = { text: value, tags: tags ?? [], parts: parts ?? NO_PARTS };
    const doc = parse(value, tags, parts);
    const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, doc.content);
    tr.setSelection(Selection.atEnd(tr.doc)).setMeta(EXTERNAL, true);
    view.dispatch(tr);
  }, [value, tags, parts]);

  const paintKey = paint ? `${paint.slashLength}:${paint.mentions}:${paint.skills.join(" ")}` : "";
  React.useLayoutEffect(() => {
    const first = !!paint?.models?.length && !modelsSeen.current;
    if (first) modelsSeen.current = true;
    paintRef.current = paint;
    const view = viewRef.current;
    if (!view) return;
    const tr = view.state.tr.setMeta(REPAINT, true);
    view.dispatch(first ? modelsLoaded(tr) : tr);
    // The key holds every field of `paint` but the models.
  }, [paintKey, paint?.models]);

  // An empty draft has no letter for "auto" to read, so it falls back to
  // LTR and the caret starts on the left in Hebrew. Use the page direction
  // until the first letter, then follow the text. The direction is in the
  // key, so a language switch on an empty draft moves the caret too.
  const dir = empty ? getActiveDir() : "auto";
  const attrKey = JSON.stringify([attributes, className, disabled, placeholder, dir]);
  React.useLayoutEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const attrs: Record<string, string> = {
      class: cn("rich-md outline-none", className),
      role: "textbox",
      "aria-multiline": "true",
      dir,
    };
    if (placeholder) attrs["aria-placeholder"] = placeholder;
    if (disabled) attrs["aria-disabled"] = "true";
    for (const [k, v] of Object.entries(attributes ?? {})) if (v !== undefined) attrs[k] = v;
    view.setProps({ attributes: attrs, editable: () => !disabled });
    // The key holds every input of the attributes.
  }, [attrKey]);

  // The view's element sits in the host, inside the positioned box.
  const box = view?.dom.parentElement?.parentElement?.getBoundingClientRect();
  const active = focused || popupFocus || stylesOpen;
  const selection = state?.selection;
  const showToolbar =
    Boolean(view && box && active && selection && !selection.empty && !disabled && !source) &&
    !selection!.$from.parent.type.spec.code &&
    linkEdit !== "popover";
  const link = state && active && !disabled && !showToolbar ? linkAt(state) : null;

  /**
   * Center a popup above a range, inside the editor box. In RTL text a range
   * starts on its right side, so the start's x alone put the popup off the
   * text. The layout effect below keeps the popup inside the box. `translate`,
   * not `transform`, so the zoom-in animation does not drop the offset.
   */
  const placeAbove = (from: number, to: number = from): React.CSSProperties => {
    if (!view || !box) return {};
    const start = view.coordsAtPos(from);
    const end = view.coordsAtPos(to);
    // A range on more than one line: center on the start of its first line.
    const sameLine = Math.abs(start.top - end.top) < 2;
    const center = sameLine ? (Math.min(start.left, end.left) + Math.max(start.right, end.right)) / 2 : start.left;
    return { left: center - box.left, top: start.top - box.top - 6, translate: "-50% -100%" };
  };

  const run = (command: Command) => {
    if (!view) return;
    command(view.state, view.dispatch, view);
    view.focus();
  };

  const applyLink = (href: string, range?: { from: number; to: number }) => {
    if (!view) return;
    const { from, to } = range ?? view.state.selection;
    const tr = view.state.tr
      .removeMark(from, to, M.link)
      .addMark(from, to, M.link.create({ href }));
    view.dispatch(tr.setSelection(TextSelection.create(tr.doc, to)));
    setLinkEdit(null);
    view.focus();
  };

  const popupFocusProps = {
    onFocus: () => setPopupFocus(true),
    onBlur: (e: React.FocusEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setPopupFocus(false);
    },
  };

  const style = state ? blockStyle(state) : "text";
  const selectionLink =
    state && selection && !selection.empty
      ? (() => {
          let href = "";
          state.doc.nodesBetween(selection.from, selection.to, (node) => {
            const m = node.marks.find((mk) => mk.type === M.link);
            if (m && !href) href = String(m.attrs.href);
          });
          return href;
        })()
      : "";

  // Clamp each popup into the editor box now that its width is known.
  React.useLayoutEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const width = wrapper.clientWidth;
    for (const el of wrapper.querySelectorAll<HTMLElement>(":scope > .rich-md-popup")) {
      const half = el.offsetWidth / 2;
      const left = parseFloat(el.style.left);
      if (Number.isNaN(left)) continue;
      el.style.left = `${half * 2 >= width ? width / 2 : Math.max(half, Math.min(left, width - half))}px`;
    }
  });

  return (
    <div ref={wrapperRef} className={cn("relative", wrapperClassName)}>
      <div ref={hostRef} />
      {empty && placeholder && !children && (
        <div
          aria-hidden
          className={cn(
            "rich-md pointer-events-none absolute inset-0 overflow-hidden text-muted-foreground",
            className,
          )}
        >
          {placeholder}
        </div>
      )}
      {children}
      {showToolbar && selection && (
        <div
          role="toolbar"
          aria-label={msg("agent.format.toolbar")}
          className={POPUP}
          style={placeAbove(selection.from, selection.to)}
          onMouseDown={linkEdit ? undefined : keepSelection}
          {...popupFocusProps}
        >
          {linkEdit === "toolbar" ? (
            <LinkField
              initial={selectionLink}
              allowMail={false}
              onApply={(href) => applyLink(href)}
              onCancel={() => {
                setLinkEdit(null);
                view?.focus();
              }}
            />
          ) : (
            <>
              <TooltipButton tooltip={msg("agent.format.link")} side="top">
                <button
                  type="button"
                  className={TOOL}
                  aria-label={msg("agent.format.link")}
                  aria-pressed={Boolean(selectionLink)}
                  onClick={() => setLinkEdit("toolbar")}
                >
                  <LinkSimple className="size-3.5" aria-hidden />
                </button>
              </TooltipButton>
              <TooltipButton tooltip={msg("agent.format.bold")} side="top">
                <button
                  type="button"
                  className={TOOL}
                  aria-label={msg("agent.format.bold")}
                  aria-pressed={state ? markActive(state, M.strong) : false}
                  onClick={() => run(toggleMark(M.strong))}
                >
                  <TextB className="size-3.5" aria-hidden />
                </button>
              </TooltipButton>
              <TooltipButton tooltip={msg("agent.format.italic")} side="top">
                <button
                  type="button"
                  className={TOOL}
                  aria-label={msg("agent.format.italic")}
                  aria-pressed={state ? markActive(state, M.em) : false}
                  onClick={() => run(toggleMark(M.em))}
                >
                  <TextItalic className="size-3.5" aria-hidden />
                </button>
              </TooltipButton>
              <span aria-hidden className="mx-0.5 h-4 w-px bg-border" />
              <DropdownMenu open={stylesOpen} onOpenChange={setStylesOpen} modal={false}>
                <DropdownMenuTrigger asChild>
                  <button type="button" className={TOOL} aria-label={msg("agent.format.styles")}>
                    <span className="text-foreground">{STYLE_LABEL[style]()}</span>
                    <CaretDown className="size-3" aria-hidden />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent
                  align="start"
                  side="top"
                  onCloseAutoFocus={(e) => {
                    e.preventDefault();
                    view?.focus();
                  }}
                >
                  {STYLES.map((s) => {
                    const StyleIcon = STYLE_ICON[s];
                    return (
                      <DropdownMenuItem
                        key={s}
                        aria-checked={s === style}
                        role="menuitemradio"
                        onSelect={() => view && applyStyle(view, s)}
                        className={cn(s === style && "font-medium")}
                      >
                        <StyleIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        {STYLE_LABEL[s]()}
                      </DropdownMenuItem>
                    );
                  })}
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          )}
        </div>
      )}
      {(link || linkEdit === "popover") && state && (
        <LinkPopover
          key={link ? `${link.from}:${link.to}` : "edit"}
          link={link}
          style={link ? placeAbove(link.from, link.to) : placeAbove(state.selection.from, state.selection.to)}
          editing={linkEdit === "popover"}
          onEdit={() => setLinkEdit("popover")}
          onApply={(href) => link && applyLink(href, link)}
          onCancel={() => {
            setLinkEdit(null);
            view?.focus();
          }}
          onRemove={() => {
            if (!view || !link) return;
            view.dispatch(view.state.tr.removeMark(link.from, link.to, M.link));
            view.focus();
          }}
          focusProps={popupFocusProps}
        />
      )}
    </div>
  );
}

/** The popover for the link at the cursor: open, edit or remove it. */
function LinkPopover({
  link,
  style,
  editing,
  onEdit,
  onApply,
  onCancel,
  onRemove,
  focusProps,
}: {
  link: { from: number; to: number; mark: Mark } | null;
  style: React.CSSProperties;
  editing: boolean;
  onEdit: () => void;
  onApply: (href: string) => void;
  onCancel: () => void;
  onRemove: () => void;
  focusProps: { onFocus: () => void; onBlur: (e: React.FocusEvent) => void };
}) {
  const href = link ? String(link.mark.attrs.href) : "";
  return (
    <div
      role="dialog"
      aria-label={msg("agent.format.link")}
      className={POPUP}
      style={style}
      onMouseDown={editing ? undefined : keepSelection}
      {...focusProps}
    >
      {editing ? (
        <LinkField initial={href} allowMail onApply={onApply} onCancel={onCancel} />
      ) : (
        <>
          <bdi dir="ltr" className="max-w-56 truncate px-1.5 text-xs text-muted-foreground">
            {href}
          </bdi>
          <TooltipButton tooltip={msg("agent.format.open_link")} side="top">
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className={TOOL}
              aria-label={msg("agent.format.open_link")}
            >
              <ArrowSquareOut className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" aria-hidden />
            </a>
          </TooltipButton>
          <TooltipButton tooltip={msg("agent.format.edit_link")} side="top">
            <button
              type="button"
              className={TOOL}
              aria-label={msg("agent.format.edit_link")}
              onClick={onEdit}
            >
              <PencilSimple className="size-3.5" aria-hidden />
            </button>
          </TooltipButton>
          <TooltipButton tooltip={msg("agent.format.remove_link")} side="top">
            <button
              type="button"
              className={TOOL}
              aria-label={msg("agent.format.remove_link")}
              onClick={onRemove}
            >
              <LinkBreak className="size-3.5" aria-hidden />
            </button>
          </TooltipButton>
        </>
      )}
    </div>
  );
}
