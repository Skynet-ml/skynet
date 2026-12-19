/**
 * The parser of a chat answer's ```ui block: JSX-like tag markup that the chat
 * draws with a fixed set of components (see ui-registry.ts).
 *
 * It reads the half-typed text of a streaming reply too. A tag that is not
 * complete yet waits for its ">", an unclosed tag closes at the end, and a tag
 * or prop outside the fixed set stays plain text or drops. It never throws and
 * never runs code: a `{...}` prop must be a literal value, and the result is
 * data that the view draws as React elements.
 */

import {
  canonicalProp,
  canonicalTag,
  isRawTag,
  type UiTag,
  type UiValue,
  // @ts-expect-error TS5097: node strip-types tests need the .ts extension.
} from "./ui-registry.ts";

export type { UiTag, UiValue } from "./ui-registry.ts";

export interface UiElement {
  kind: "element";
  tag: UiTag;
  props: Record<string, UiValue>;
  /** The `key` prop: keeps the element's state while siblings before it stream in. */
  key?: string;
  children: UiNode[];
  /** The source closed this element: by its own closing tag, or as a self-closing tag. */
  closed: boolean;
}

export interface UiText {
  kind: "text";
  text: string;
}

export type UiNode = UiElement | UiText;

export type UiDiagnosticCode =
  | "source_limit"
  | "depth_limit"
  | "element_limit"
  | "mismatched_close"
  | "unterminated_tag"
  | "invalid_attribute"
  | "unclosed_block"
  | "unsupported_expression";

export interface UiDiagnostic {
  code: UiDiagnosticCode;
  /** The offset in the source where the problem starts. */
  at: number;
}

// A model that loops can write a block without end; past these limits the
// rest shows as text, so one reply cannot draw an unbounded tree.
export const MAX_DEPTH = 24;
export const MAX_ELEMENTS = 2000;
export const MAX_SOURCE = 262_144;
const MAX_LITERAL_DEPTH = 64;
// One hostile block can hold a problem per few characters; nobody needs more than this many.
const MAX_DIAGNOSTICS = 100;

// Characters that draw nothing or reorder text let a button send words its label does not
// show: tag characters and variation selectors can hide whole sentences, "\u202Eetaled" reads
// as "deleted", and a right-to-left mark can swap two numbers. Only the joiners, which shape
// letters and emoji, and the emoji style selectors stay.
// Format characters (Cf) go too: some, such as the hieroglyph format controls, draw nothing.
const HIDDEN =
  /(?![\t\n\r\u200C\u200D\uFE0E\uFE0F])[\p{Default_Ignorable_Code_Point}\p{Cc}\p{Cf}]/gu;

// A joiner or style selector draws nothing where it shapes nothing, so a run of them could
// carry a hidden code. Keep one only where it changes a glyph: a joiner between two emoji;
// a joiner or non-joiner between two letters of a script that joins its letters, or after
// an Indic virama and before a letter of an Indic script; a joiner after a Malayalam virama,
// which makes a chillu in the old encoding; a style selector after an emoji or a keycap base.
const JOINING = "\\p{sc=Arabic}\\p{sc=Syriac}\\p{sc=Mongolian}";
const INDIC =
  "\\p{sc=Devanagari}\\p{sc=Bengali}\\p{sc=Gurmukhi}\\p{sc=Gujarati}\\p{sc=Oriya}\\p{sc=Tamil}" +
  "\\p{sc=Telugu}\\p{sc=Kannada}\\p{sc=Malayalam}\\p{sc=Sinhala}";
const VIRAMA = "\\u094D\\u09CD\\u0A4D\\u0ACD\\u0B4D\\u0BCD\\u0C4D\\u0CCD\\u0D4D\\u0DCA";
const EMOJI_JOINED =
  "(?<=[\\p{Extended_Pictographic}\\p{Emoji_Modifier}\\uFE0F]\\u200D)\\p{Extended_Pictographic}";
const LETTER_JOINED =
  `(?<=[${JOINING}][\\u200C\\u200D])(?=\\p{L})[${JOINING}]` +
  `|(?<=[${VIRAMA}][\\u200C\\u200D])(?=\\p{L})[${INDIC}]` +
  "|(?<=\\u0D4D\\u200D)(?!\\p{M})";
const STRAY_JOINER = new RegExp(
  [
    `\\u200D(?!${EMOJI_JOINED})(?!${LETTER_JOINED})`,
    `\\u200C(?!${LETTER_JOINED})`,
    "(?<![\\p{Extended_Pictographic}#*0-9])[\\uFE0E\\uFE0F]",
    "(?<=[#*0-9])[\\uFE0E\\uFE0F](?!\\u20E3)",
  ].join("|"),
  "gu",
);

// Two or more blank lines in a row.
const BLANK_LINES = /\n\s*\n/g;

// A wide or non-breaking space, U+2800 or U+1D159, draws as a blank that a run of spaces cannot
// collapse, so it counts as a plain space. U+3000 keeps the width of one CJK letter.
const BLANK_SPACE = /(?![ \u3000])[\p{Zs}\u2800\u{1D159}]/gu;

// A half of a surrogate pair is not a character: it shows as one mark and breaks UTF-8.
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;

/** Drop the characters that draw nothing, so text shows all it holds and nothing more. */
const clean = (text: string) =>
  text
    .replace(LONE_SURROGATE, "\uFFFD")
    .replace(HIDDEN, "")
    // A joiner that a stray selector kept shows only once that selector is gone; two passes
    // are enough, as no other drop changes what comes before a joiner.
    .replace(STRAY_JOINER, "")
    .replace(STRAY_JOINER, "")
    .replace(BLANK_SPACE, " ");

// Whitespace between blocks would add a flex item; anywhere else it is a word gap.
const BLOCK_PARENTS = new Set<string>([
  "fragment",
  "box",
  "col",
  "row",
  "stack",
  "card",
  "grid",
  "grid-item",
  "form",
  "table",
  "tr",
  "list",
]);

// Controls and dividers draw no content, so as in HTML their tag needs no close: without
// this, `<input>` would swallow every sibling after it.
const VOID_TAGS = new Set<string>([
  "input",
  "textarea",
  "date-picker",
  "select",
  "radio-group",
  "segmented-control",
  "slider",
  "divider",
  "spacer",
  "progress",
  "loading",
]);

// A checkbox or button with a text label prop, or a stat with a text value prop, draws nothing
// else, so its tag needs no close either. Without that prop the content gives the label or value.
const PROP_VOID_TAGS: Record<string, string> = {
  checkbox: "label",
  button: "label",
  stat: "value",
};

/** True when `value` can be the label or value that closes a tag in PROP_VOID_TAGS. */
function isTextValue(value: UiValue | undefined): boolean {
  return typeof value === "string" || typeof value === "number";
}

const ENTITIES: Record<string, string> = { lt: "<", gt: ">", amp: "&", quot: '"', apos: "'" };

/** Replace the five XML entities; any other "&" stays as typed. */
function decode(text: string): string {
  return text.replace(/&(lt|gt|amp|quot|apos);/g, (_, name: string) => ENTITIES[name] ?? "");
}

const isNameStart = (c: string) => /[A-Za-z]/.test(c);
const isNameChar = (c: string) => /[\w-]/.test(c);
const isSpace = (c: string) => c === " " || c === "\t" || c === "\n" || c === "\r";

type RawProp = { name: string; at: number } & (
  | { kind: "bare" }
  | { kind: "string"; value: string }
  | { kind: "braced"; source: string }
);

/**
 * One scanned tag. `partial` means the source ends inside it, so more text may complete it;
 * `invalid` means it cannot be a tag and its "<" is text.
 */
type Scan =
  | {
      kind: "tag";
      end: number;
      name: string;
      closing: boolean;
      selfClosing: boolean;
      props: RawProp[];
    }
  | { kind: "partial" }
  | { kind: "invalid"; at: number };

/**
 * The end of a `{...}` value that opens at `start`, or -1 when the source ends first.
 *
 * Strings inside skip their braces, so `{"}"}` ends after the second brace.
 */
function bracedEnd(source: string, start: number): number {
  let depth = 0;
  for (let i = start; i < source.length; i++) {
    const c = source.charAt(i);
    if (c === '"' || c === "'" || c === "`") {
      i++;
      while (i < source.length && source.charAt(i) !== c) i += source.charAt(i) === "\\" ? 2 : 1;
      if (i >= source.length) return -1;
    } else if (c === "{") depth++;
    else if (c === "}" && --depth === 0) return i + 1;
  }
  return -1;
}

/**
 * Scan the tag that opens with the "<" at `lt`.
 *
 * An invalid scan returns where it stopped. The parser keeps the text up to there and goes
 * on from that point, so it reads each character once: a rescan from each "<" inside a long
 * quote or brace would be quadratic.
 */
function scanTag(source: string, lt: number): Scan {
  let i = lt + 1;
  const at = (k: number) => source.charAt(k);
  const end = () => i >= source.length;
  const closing = at(i) === "/";
  if (closing) i++;
  if (end()) return { kind: "partial" };
  // A fragment: <> or </>.
  if (at(i) === ">")
    return { kind: "tag", end: i + 1, name: "", closing, selfClosing: false, props: [] };
  if (!isNameStart(at(i))) return { kind: "invalid", at: i };
  const nameStart = i;
  while (!end() && isNameChar(at(i))) i++;
  const name = source.slice(nameStart, i);
  const props: RawProp[] = [];
  for (;;) {
    const before = i;
    while (!end() && isSpace(at(i))) i++;
    if (end()) return { kind: "partial" };
    const c = at(i);
    if (c === ">") return { kind: "tag", end: i + 1, name, closing, selfClosing: false, props };
    if (c === "/") {
      if (i + 1 >= source.length) return { kind: "partial" };
      return at(i + 1) === ">"
        ? { kind: "tag", end: i + 2, name, closing, selfClosing: true, props }
        : { kind: "invalid", at: i };
    }
    // A closing tag holds no props, and props need space before them.
    if (closing || i === before || !/[A-Za-z_]/.test(c)) return { kind: "invalid", at: i };
    const propAt = i;
    const propStart = i;
    while (!end() && isNameChar(at(i))) i++;
    const propName = source.slice(propStart, i);
    let j = i;
    while (j < source.length && isSpace(at(j))) j++;
    if (j >= source.length) return { kind: "partial" };
    if (at(j) !== "=") {
      props.push({ kind: "bare", name: propName, at: propAt });
      continue;
    }
    j++;
    while (j < source.length && isSpace(at(j))) j++;
    if (j >= source.length) return { kind: "partial" };
    const q = at(j);
    if (q === '"' || q === "'") {
      const close = source.indexOf(q, j + 1);
      if (close < 0) return { kind: "partial" };
      props.push({ kind: "string", name: propName, at: propAt, value: source.slice(j + 1, close) });
      i = close + 1;
    } else if (q === "{") {
      const close = bracedEnd(source, j);
      if (close < 0) return { kind: "partial" };
      props.push({
        kind: "braced",
        name: propName,
        at: propAt,
        source: source.slice(j + 1, close - 1),
      });
      i = close;
    } else return { kind: "invalid", at: j };
  }
}

/**
 * Read a JavaScript literal: a string, number, true, false, null, array or object.
 *
 * Args:
 *   text: The text inside a prop's braces.
 *
 * Returns:
 *   The value, or undefined when the text is anything else: a name, a call, an
 *   expression or an element. Nothing in it ever runs.
 */
export function parseLiteral(text: string): UiValue | undefined {
  let i = 0;
  const fail = Symbol("fail");
  const ws = () => {
    while (i < text.length && isSpace(text.charAt(i))) i++;
  };
  const value = (depth: number): UiValue | typeof fail => {
    if (depth > MAX_LITERAL_DEPTH) return fail;
    ws();
    const c = text.charAt(i);
    if (c === '"' || c === "'" || c === "`") return str(c);
    if (c === "[") {
      i++;
      const items: UiValue[] = [];
      for (;;) {
        ws();
        if (text.charAt(i) === "]") {
          i++;
          return items;
        }
        const item = value(depth + 1);
        if (item === fail) return fail;
        items.push(item);
        ws();
        if (text.charAt(i) === ",") i++;
        else if (text.charAt(i) !== "]") return fail;
      }
    }
    if (c === "{") {
      i++;
      const obj: Record<string, UiValue> = {};
      for (;;) {
        ws();
        if (text.charAt(i) === "}") {
          i++;
          return obj;
        }
        const q = text.charAt(i);
        let key: string | typeof fail;
        if (q === '"' || q === "'") key = str(q);
        else {
          const m = /^[A-Za-z_$][\w$-]*|^\d+/.exec(text.slice(i, i + 256));
          if (!m) return fail;
          key = m[0];
          i += key.length;
        }
        if (key === fail) return fail;
        ws();
        if (text.charAt(i) !== ":") return fail;
        i++;
        const item = value(depth + 1);
        if (item === fail) return fail;
        // An own property even for "__proto__", so a key never reaches the prototype.
        Object.defineProperty(obj, key, {
          value: item,
          enumerable: true,
          writable: true,
          configurable: true,
        });
        ws();
        if (text.charAt(i) === ",") i++;
        else if (text.charAt(i) !== "}") return fail;
      }
    }
    const m = /^(?:-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|true|false|null)(?![\w$])/.exec(
      text.slice(i, i + 64),
    );
    if (!m) return fail;
    i += m[0].length;
    if (m[0] === "true") return true;
    if (m[0] === "false") return false;
    if (m[0] === "null") return null;
    return Number(m[0]);
  };
  const ESC: Record<string, string> = {
    n: "\n",
    t: "\t",
    r: "\r",
    b: "\b",
    f: "\f",
    v: "\v",
    "0": "\0",
  };
  const str = (q: string): string | typeof fail => {
    i++;
    let out = "";
    while (i < text.length) {
      const c = text.charAt(i);
      if (c === q) {
        i++;
        // An escape like \u202E could build a character that the source scan removed.
        return clean(out);
      }
      // A template literal with a ${...} part is an expression.
      if (q === "`" && c === "$" && text.charAt(i + 1) === "{") return fail;
      if (c === "\\") {
        const e = text.charAt(i + 1);
        if (e === "u" && /^[0-9a-fA-F]{4}$/.test(text.slice(i + 2, i + 6))) {
          out += String.fromCharCode(parseInt(text.slice(i + 2, i + 6), 16));
          i += 6;
          continue;
        }
        out += ESC[e] ?? e;
        i += 2;
        continue;
      }
      out += c;
      i++;
    }
    return fail;
  };
  const result = value(0);
  ws();
  return result === fail || i < text.length ? undefined : result;
}

// A fence opens with 3 or more marks, and its closing run of the same length
// streams in one mark at a time. A run that closes the fence ends `streaming`,
// so while streaming, a last line of marks only may still be that closing run.
const HALF_FENCE = /(?:^|\n)[ \t]{0,3}(?:`+|~+)$/;

/** The root that holds the top-level nodes while the parser runs. */
const rootElement = (): UiElement => ({
  kind: "element",
  tag: "fragment",
  props: {},
  children: [],
  closed: false,
});

/**
 * Parse the markup of one ui block into a tree, with the problems it found.
 *
 * Args:
 *   source: The block's text, complete or cut anywhere while it streams.
 *   streaming: The text may still grow, so a half-typed tag at its end is held back.
 *
 * Returns:
 *   The top-level nodes and the diagnostics. Text between tags keeps its words;
 *   whitespace-only text drops.
 */
export function parseUiSource(
  source: string,
  streaming = false,
): { nodes: UiNode[]; diagnostics: UiDiagnostic[] } {
  const diagnostics: UiDiagnostic[] = [];
  const report = (code: UiDiagnosticCode, at: number) => {
    if (diagnostics.length < MAX_DIAGNOSTICS) diagnostics.push({ code, at });
  };
  if (source.length > MAX_SOURCE) {
    report("source_limit", MAX_SOURCE);
    source = source.slice(0, MAX_SOURCE);
  }
  // Later offsets count in the source without these characters.
  source = clean(source);
  // The fence's closing ``` arrives one mark at a time; its first marks are not text.
  if (streaming) source = source.replace(HALF_FENCE, "");
  const root = rootElement();
  const stack: UiElement[] = [root];
  let elements = 0;
  // Opening tags past the limits that showed as text, so their closing tags show as text too.
  const textOpen = new Map<string, number>();
  // The last tag, when its prop closed it: its own close tag may follow and must close nothing.
  let propClosed: UiTag | null = null;
  // The same, for a tag past a limit that shows as text: its close shows as text too.
  let textPropClosed: UiTag | null = null;
  let rawOpen = false;
  let text = "";
  const flush = () => {
    // Models indent their markup. As in JSX, whitespace that holds a line break at either end
    // drops, and each line keeps no indent; the text draws with pre-wrap.
    // Scan the edges by hand: a trailing-whitespace regex retries at each start, which is
    // quadratic on long whitespace runs in model output.
    let start = 0;
    while (start < text.length && /\s/.test(text.charAt(start))) start++;
    let end = text.length;
    while (end > start && /\s/.test(text.charAt(end - 1))) end--;
    const kept = text
      .slice(
        text.slice(0, start).includes("\n") ? start : 0,
        text.slice(end).includes("\n") ? end : text.length,
      )
      .replace(/\n[ \t]+/g, "\n");
    const parent = stack[stack.length - 1]!;
    // A run of blank lines could push a form's fields far below its button.
    const shown = decode(kept)
      .replace(/\r\n?|[\u2028\u2029]/g, "\n")
      .replace(BLANK_LINES, "\n\n");
    if (shown.trim() || (shown && !BLOCK_PARENTS.has(parent.tag)))
      parent.children.push({ kind: "text", text: shown });
    text = "";
  };
  const readProps = (tag: UiTag, raw: RawProp[]) => {
    const props: Record<string, UiValue> = {};
    let key: string | undefined;
    for (const prop of raw) {
      let value: UiValue | undefined;
      if (prop.kind === "bare") value = true;
      else if (prop.kind === "string") value = decode(prop.value);
      else {
        value = parseLiteral(prop.source);
        if (value === undefined) {
          report("unsupported_expression", prop.at);
          continue;
        }
      }
      if (prop.name === "key") {
        if (typeof value === "string" || typeof value === "number") key = String(value);
        continue;
      }
      const name = canonicalProp(tag, prop.name);
      if (name === null) {
        report("invalid_attribute", prop.at);
        continue;
      }
      props[name] = value;
    }
    return { props, key };
  };
  let i = 0;
  while (i < source.length) {
    const lt = source.indexOf("<", i);
    if (lt < 0) {
      text += source.slice(i);
      break;
    }
    text += source.slice(i, lt);
    const scan = scanTag(source, lt);
    if (scan.kind === "partial") {
      if (streaming) break;
      // A tag that never ends takes the rest of the source with it, as a quote or brace
      // that never closes would in JSX; this also keeps the scan linear.
      report("unterminated_tag", lt);
      text += source.slice(lt);
      break;
    }
    if (scan.kind === "invalid") {
      text += source.slice(lt, scan.at);
      i = scan.at;
      continue;
    }
    const whole = source.slice(lt, scan.end);
    i = scan.end;
    const tag: UiTag | null = scan.name === "" ? "fragment" : canonicalTag(scan.name);
    if (tag === null) {
      text += whole;
      continue;
    }
    // "a<b and c>d" compares; it is not a bold tag. A short name that models also use in
    // text is a tag only when each bare prop on it is one that the element reads.
    if (
      tag !== scan.name.toLowerCase() &&
      scan.props.some((prop) => prop.kind === "bare" && canonicalProp(tag, prop.name) === null)
    ) {
      text += whole;
      continue;
    }
    if (!scan.closing && (stack.length > MAX_DEPTH || elements >= MAX_ELEMENTS)) {
      report(stack.length > MAX_DEPTH ? "depth_limit" : "element_limit", lt);
      // The last copy of a prop that readProps can read wins, as there.
      const voidProp = scan.props.findLast(
        (prop) =>
          canonicalProp(tag, prop.name) === PROP_VOID_TAGS[tag] &&
          (prop.kind !== "braced" || parseLiteral(prop.source) !== undefined),
      );
      const byProp =
        voidProp?.kind === "string" ||
        (voidProp?.kind === "braced" && isTextValue(parseLiteral(voidProp.source)));
      const empty = scan.selfClosing || VOID_TAGS.has(tag) || byProp;
      if (!empty) textOpen.set(tag, (textOpen.get(tag) ?? 0) + 1);
      propClosed = null;
      textPropClosed = byProp && !scan.selfClosing && !VOID_TAGS.has(tag) ? tag : null;
      text += whole;
      continue;
    }
    const pending = textOpen.get(tag) ?? 0;
    if (scan.closing && pending > 0) {
      textOpen.set(tag, pending - 1);
      propClosed = null;
      textPropClosed = null;
      text += whole;
      continue;
    }
    const closedByProp = propClosed;
    const textClosedByProp = textPropClosed;
    propClosed = null;
    textPropClosed = null;
    if (scan.closing && tag === textClosedByProp) {
      text += whole;
      continue;
    }
    if (scan.closing) {
      const skip = VOID_TAGS.has(tag) || tag === closedByProp;
      const at = skip ? -1 : stack.findLastIndex((el, index) => index > 0 && el.tag === tag);
      if (at > 0) {
        flush();
        stack[at]!.closed = true;
        stack.length = at;
        continue;
      }
      // A close that closes nothing leaves the text around it in one piece.
      if (skip) continue;
      // A short name that closes nothing was text, as "</b>" in prose.
      if (tag !== scan.name.toLowerCase()) text += whole;
      else if (!Object.hasOwn(PROP_VOID_TAGS, tag)) report("mismatched_close", lt);
      continue;
    }
    flush();
    const { props, key } = readProps(tag, scan.props);
    // As in HTML, a new list item ends the open one, so the two do not merge.
    if (tag === "list-item" && stack[stack.length - 1]!.tag === "list-item") {
      stack[stack.length - 1]!.closed = true;
      stack.pop();
    }
    const element: UiElement = {
      kind: "element",
      tag,
      props,
      ...(key === undefined ? {} : { key }),
      children: [],
      closed:
        scan.selfClosing ||
        VOID_TAGS.has(tag) ||
        (Object.hasOwn(PROP_VOID_TAGS, tag) && isTextValue(props[PROP_VOID_TAGS[tag]!])),
    };
    elements += 1;
    stack[stack.length - 1]?.children.push(element);
    if (element.closed && !scan.selfClosing && !VOID_TAGS.has(tag)) propClosed = tag;
    if (element.closed) continue;
    if (!isRawTag(tag)) {
      stack.push(element);
      continue;
    }
    // Code, math and markdown keep their text as typed: a "<" inside is not a tag.
    const closeTag = new RegExp(`</${scan.name}\\s*>`, "gi");
    closeTag.lastIndex = i;
    const close = closeTag.exec(source);
    let body = close ? source.slice(i, close.index) : source.slice(i);
    // While streaming, the end may be the first marks of the closing tag.
    if (!close && streaming) body = body.replace(/<\/?[\w-]*\s*$/, "");
    body = body.replace(/^[ \t]*\n/, "").replace(/\n[ \t]*$/, "");
    // Code and escape show text, and models write "&lt;" there as in HTML.
    if (tag === "code" || tag === "escape") body = decode(body);
    if (body) element.children.push({ kind: "text", text: body });
    element.closed = close !== null;
    // A raw element is never on the stack, so the check after the loop cannot see it open.
    if (!close && !streaming) rawOpen = true;
    i = close ? close.index + close[0].length : source.length;
  }
  flush();
  if (!streaming && (stack.length > 1 || rawOpen)) report("unclosed_block", source.length);
  return { nodes: root.children, diagnostics };
}

/** Parse the markup of one ui block into a tree; see `parseUiSource`. */
export function parseUiBlock(source: string, streaming = false): UiNode[] {
  return parseUiSource(source, streaming).nodes;
}

/** The literal content of a raw element (code, escape, markdown, math), spaces kept. */
export function rawText(node: UiElement): string {
  return node.children
    .map((child) => (child.kind === "text" ? child.text : ""))
    .join("")
    .replace(BLANK_LINES, "\n\n");
}

/** The plain text inside `node`: what a button shows, and what it sends or copies. */
export function uiText(node: UiNode): string {
  return allText(node).trim();
}

/** The text inside `node` as typed, so a space at the edge of a nested mark stays a word gap. */
function allText(node: UiNode): string {
  return node.kind === "text" ? node.text : node.children.map(allText).join("");
}
