/**
 * The parser of a chat answer's ```ui block: JSX-like tag markup that the chat
 * draws with a fixed set of components (see ui-registry.ts).
 *
 * It reads the half-typed text of a streaming reply too. A tag that is not
 * complete yet waits for its ">", an unclosed tag closes at the end, and a tag
 * or prop outside the fixed set stays plain text or drops. It never throws and
 * never runs code: a `{...}` prop must be a literal value, a `{...}` in text
 * shows only a string or number literal, and the result is data that the view
 * draws as React elements.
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
  | "pending_tag"
  | "invalid_attribute"
  | "unclosed_block"
  | "unsupported_expression"
  | "unsupported_comment";

export interface UiDiagnostic {
  code: UiDiagnosticCode;
  /** The offset in the source where the problem starts. */
  at: number;
}

// A model that loops can write a block without end; past these limits the
// rest shows as text, so one reply cannot draw an unbounded tree.
export const MAX_DEPTH = 64;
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
export const clean = (text: string) =>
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

// Controls, dividers and charts draw no content, so as in HTML their tag needs no close:
// without this, `<input>` would swallow every sibling after it.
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
  "chart",
  "pie-chart",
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
  // An unquoted value, as in `size=sm`.
  | { kind: "token"; value: string }
  | { kind: "braced"; source: string }
);

const JSON_ESCAPES: Record<string, string> = {
  '"': '"',
  "\\": "\\",
  "/": "/",
  b: "\b",
  f: "\f",
  n: "\n",
  r: "\r",
  t: "\t",
};

/**
 * Read the escapes of a double-quoted prop as JSON does: `\"`, `\n`, `\u0041` and the rest.
 *
 * An escape that JSON does not know keeps its character and drops the backslash.
 */
function unescapeJson(text: string): string {
  return text.replace(/\\(u[0-9A-Fa-f]{4}|[\s\S])/g, (_, code: string) =>
    code.length === 5
      ? String.fromCharCode(parseInt(code.slice(1), 16))
      : (JSON_ESCAPES[code] ?? code),
  );
}

/** The end of the quote that opens at `start`; a double quote skips its escapes. */
function quoteEnd(source: string, start: number): number {
  const q = source.charAt(start);
  if (q === "'") return source.indexOf(q, start + 1);
  for (let i = start + 1; i < source.length; i++) {
    const c = source.charAt(i);
    if (c === "\\") i++;
    else if (c === q) return i;
  }
  return -1;
}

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
      const close = quoteEnd(source, j);
      if (close < 0) return { kind: "partial" };
      const raw = source.slice(j + 1, close);
      props.push({
        kind: "string",
        name: propName,
        at: propAt,
        // An escape can spell a character that clean() drops, so the value is cleaned again.
        value: q === '"' ? clean(unescapeJson(raw)) : raw,
      });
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
    } else if (/[^\s<>"'=`{}/]/.test(q)) {
      // An unquoted value runs to a space or the tag's end, as in HTML.
      let k = j;
      while (k < source.length && /[^\s<>"'=`{}]/.test(at(k)) && !source.startsWith("/>", k)) k++;
      if (k >= source.length) return { kind: "partial" };
      props.push({ kind: "token", name: propName, at: propAt, value: source.slice(j, k) });
      i = k;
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

/**
 * Finds the next "<" or "{" in text that may start a tag or an expression.
 *
 * As in Markdown, code spans, code fences and `\(...\)` or `\[...\]` math hold their text as
 * typed, so a "<" or "{" in them is text. A code span or math without its close is text too.
 * A code span ends before the next tag of a drawn element: a stray backtick must not take the
 * tags after it, nor turn a card that already drew back into text when a later backtick streams.
 */
class TextSkipper {
  // Backtick run lengths with no later run of the same length: each such search runs once,
  // so the scan stays near linear on text with many stray backticks.
  private readonly unmatched = new Set<number>();
  // Math closes ("\\)" or "\\]") that no longer occur: a later open searches for them no more.
  private readonly unclosed = new Set<string>();

  // The offsets of each open or close tag of a drawn element, found on the first backtick.
  private tagStarts: number[] | null = null;

  private readonly source: string;

  /**
   * Args:
   *   source: The block's text.
   */
  constructor(source: string) {
    this.source = source;
  }

  /**
   * The offset of the next "<" or "{" at or after `from` outside code and math, or -1.
   *
   * Args:
   *   from: Where the search starts.
   *
   * Returns:
   *   The offset, or -1 when the text has no more.
   */
  next(from: number): number {
    const source = this.source;
    const special = /[<{`~\\]/g;
    special.lastIndex = from;
    for (let m = special.exec(source); m; m = special.exec(source)) {
      const at = m.index;
      const c = source.charAt(at);
      if (c === "<" || c === "{") return at;
      if (c === "\\") {
        const pair = source.charAt(at + 1);
        const end = pair === "(" ? "\\)" : pair === "[" ? "\\]" : null;
        const close = end && !this.unclosed.has(end) ? source.indexOf(end, at + 2) : -1;
        if (end && close < 0) this.unclosed.add(end);
        special.lastIndex = close >= 0 ? close + 2 : at + 1;
        continue;
      }
      let runEnd = at;
      while (source.charAt(runEnd) === c) runEnd++;
      const run = runEnd - at;
      // A fence starts a line, after at most 3 spaces. Four characters back are enough to
      // tell, and a longer look back would make the scan quadratic. "^" can only match when
      // the slice is the start of the source.
      const before = source.slice(Math.max(0, at - 4), at);
      if (run >= 3 && /(?:^|\n)[ \t]{0,3}$/.test(before)) {
        special.lastIndex = this.fenceEnd(at, c, run);
        continue;
      }
      if (c === "`") {
        special.lastIndex = this.spanEnd(runEnd, run);
        continue;
      }
      special.lastIndex = runEnd;
    }
    return -1;
  }

  /** The end of a fence that opens at `at`: after its closing line, or the end of the text. */
  private fenceEnd(at: number, mark: string, run: number): number {
    const close = new RegExp(
      `\\n[ \\t]{0,3}${mark === "`" ? "`" : "~"}{${run},}[ \\t]*(?=\\n|$)`,
      "g",
    );
    close.lastIndex = at + run;
    const found = close.exec(this.source);
    return found ? found.index + found[0].length : this.source.length;
  }

  /**
   * The end of a code span whose opening run of `run` backticks ends at `from`.
   *
   * Args:
   *   from: The offset after the opening run.
   *   run: The length of the opening run.
   *
   * Returns:
   *   The offset after the closing run, or `from` when the marks are text.
   */
  private spanEnd(from: number, run: number): number {
    if (this.unmatched.has(run)) return from;
    const runs = /`+/g;
    runs.lastIndex = from;
    for (let m = runs.exec(this.source); m; m = runs.exec(this.source))
      if (m[0].length === run) {
        const tag = this.nextTag(from);
        return tag >= 0 && tag < m.index ? from : m.index + run;
      }
    this.unmatched.add(run);
    return from;
  }

  /**
   * The offset of the next open or close tag of a drawn element at or after `from`, or -1.
   *
   * Args:
   *   from: Where the search starts.
   *
   * Returns:
   *   The offset, or -1 when the text has no more.
   */
  private nextTag(from: number): number {
    if (this.tagStarts === null) {
      this.tagStarts = [];
      for (const m of this.source.matchAll(KNOWN_TAG))
        if (m[1] === undefined || canonicalTag(m[1]) !== null) this.tagStarts.push(m.index);
    }
    const starts = this.tagStarts;
    let lo = 0;
    let hi = starts.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (starts[mid]! < from) lo = mid + 1;
      else hi = mid;
    }
    return lo < starts.length ? starts[lo]! : -1;
  }
}

/** An open or close tag, or a fragment's; its name, when it has one, decides if it draws. */
const KNOWN_TAG = /<\/?(?:([A-Za-z][\w-]*)|>)/g;

/** Expression ends: not an expression; its "{" is text. */
const NOT_EXPRESSION = -2;

/** A "<" that can start a tag (or a fragment). */
const TAG_START = /<[A-Za-z/>]/g;

/** A close tag, or a fragment close. */
const CLOSE_TAG = /<\/([A-Za-z][\w-]*)?\s*>/y;

/**
 * True when a close tag of `enclosing` lies in `source` between `from` and `to`.
 *
 * Args:
 *   source: The block's text.
 *   closes: Finds the next "</".
 *   from: Where the search starts.
 *   to: Where the search ends.
 *   enclosing: The innermost open element, or null at the top level.
 *
 * Returns:
 *   Whether text from `from` to `to` would run past the end of the enclosing element.
 */
function closesTag(
  source: string,
  closes: NextMatch,
  from: number,
  to: number,
  enclosing: UiTag | null,
): boolean {
  if (enclosing === null) return false;
  for (let at = closes.find(from); at >= 0 && at < to; at = closes.find(at + 1)) {
    CLOSE_TAG.lastIndex = at;
    const m = CLOSE_TAG.exec(source);
    if (m && (m[1] ? canonicalTag(m[1]) : "fragment") === enclosing) return true;
  }
  return false;
}

/**
 * Finds the next match of one pattern, and reuses the last answer while it still holds,
 * so a run of stray "{" in text does not search the same text again each time.
 */
class NextMatch {
  private from = Infinity;
  private at = -1;

  private readonly source: string;
  private readonly pattern: RegExp;

  constructor(source: string, pattern: RegExp) {
    this.source = source;
    this.pattern = new RegExp(pattern.source, "g");
  }

  /**
   * The offset of the next match at or after `from`, or -1.
   *
   * Args:
   *   from: Where the search starts.
   *
   * Returns:
   *   The offset, or -1 when the text has no more.
   */
  find(from: number): number {
    if (this.from <= from && (this.at < 0 || this.at >= from)) return this.at;
    this.pattern.lastIndex = from;
    this.from = from;
    this.at = this.pattern.exec(this.source)?.index ?? -1;
    return this.at;
  }
}

/**
 * Finds the next whole open or close tag of a drawn element, and reuses the last answer
 * while it still holds, so each tag scans at most once while the parse moves forward.
 */
class NextDrawnTag {
  private from = Infinity;
  private at = -1;

  private readonly source: string;
  private readonly pattern = new RegExp(KNOWN_TAG.source, "g");

  /**
   * Args:
   *   source: The block's text.
   */
  constructor(source: string) {
    this.source = source;
  }

  /**
   * The offset of the next whole tag of a drawn element at or after `from`, or -1.
   *
   * Args:
   *   from: Where the search starts.
   *
   * Returns:
   *   The offset, or -1 when the text has no more, or the next one is not complete yet.
   */
  find(from: number): number {
    if (this.from <= from && (this.at < 0 || this.at >= from)) return this.at;
    this.from = from;
    this.at = -1;
    this.pattern.lastIndex = from;
    for (let m = this.pattern.exec(this.source); m; m = this.pattern.exec(this.source)) {
      if (m[1] !== undefined && canonicalTag(m[1]) === null) continue;
      const scan = scanTag(this.source, m.index);
      if (scan.kind === "partial") break;
      if (scan.kind === "tag") {
        this.at = m.index;
        break;
      }
      // An invalid "<" is text up to where its scan stopped; a "<" inside that span would
      // scan the same text again, and nested braces would make the search quadratic.
      this.pattern.lastIndex = Math.max(scan.at, m.index + 1);
    }
    return this.at;
  }
}

/**
 * The end of a `{...}` expression in text that opens at `start`.
 *
 * Only a string literal or a comment can hold a "}" that does not close it. Any other content
 * shows as typed, so its first "}" ends it. An expression stays in the text of its element: a
 * "{" whose close lies past a tag (or past the close of `enclosing`) is a plain "{".
 *
 * Args:
 *   source: The block's text.
 *   start: The offset of the "{".
 *   tags: Finds the next "<" that can start a tag.
 *   braces: Finds the next "}".
 *   closes: Finds the next "</".
 *   commentEnds: Finds the next comment end.
 *   enclosing: The innermost open element, or null at the top level.
 *
 * Returns:
 *   The offset after the "}", -1 when nothing closes it yet, or NOT_EXPRESSION.
 */
function expressionEnd(
  source: string,
  start: number,
  tags: NextMatch,
  braces: NextMatch,
  closes: NextMatch,
  commentEnds: NextMatch,
  enclosing: UiTag | null,
): number {
  let i = start + 1;
  while (isSpace(source.charAt(i))) i++;
  const c = source.charAt(i);
  let literalEnd = -1;
  if (c === '"' || c === "'") {
    const close = quoteEnd(source, i);
    if (close < 0) return -1;
    literalEnd = close + 1;
  } else if (source.startsWith("/*", i)) {
    // A shared search: a run of "{/*" before one "*/" must not scan to it from each "{".
    const close = commentEnds.find(i + 2);
    if (close < 0) return -1;
    literalEnd = close + 2;
  }
  if (literalEnd >= 0) {
    let j = literalEnd;
    while (isSpace(source.charAt(j))) j++;
    // A string or a comment may hold tags as text, but only when the "}" follows it.
    if (source.charAt(j) === "}")
      return closesTag(source, closes, start, j, enclosing) ? NOT_EXPRESSION : j + 1;
    i = literalEnd;
  }
  const end = braces.find(i);
  const tag = tags.find(start + 1);
  if (tag >= 0 && (end < 0 || tag < end)) return NOT_EXPRESSION;
  return end < 0 ? -1 : end + 1;
}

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
 *   whitespace-only text drops. While streaming, a half-typed tag that the parse holds
 *   back adds a last "pending_tag" diagnostic at its "<", past the diagnostics cap.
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
      // In HTML and JSX each on* name is an event handler, which is code whatever its value.
      if (/^on/i.test(prop.name)) {
        report("unsupported_expression", prop.at);
        continue;
      }
      let value: UiValue | undefined;
      if (prop.kind === "bare") value = true;
      else if (prop.kind === "string" || prop.kind === "token") value = decode(prop.value);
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
  const closes = new NextMatch(source, /<\//g);
  const skips = new TextSkipper(source);
  const tagStarts = new NextMatch(source, TAG_START);
  const braces = new NextMatch(source, /\}/g);
  const commentEnds = new NextMatch(source, /\*\//g);
  const drawnTags = new NextDrawnTag(source);
  // The first "{" in text that found no close: each later "{" is text without a search.
  let noExpression = Infinity;
  let i = 0;
  while (i < source.length) {
    const enclosing = stack.length > 1 ? stack[stack.length - 1]!.tag : null;
    const lt = skips.next(i);
    if (lt < 0) {
      text += source.slice(i);
      break;
    }
    text += source.slice(i, lt);
    if (source.charAt(lt) === "{") {
      const close =
        lt < noExpression
          ? expressionEnd(source, lt, tagStarts, braces, closes, commentEnds, enclosing)
          : -1;
      if (close === NOT_EXPRESSION) {
        text += "{";
        i = lt + 1;
        continue;
      }
      if (close < 0) {
        // A quote or comment that does not close yet holds back the rest while the block
        // streams, but only up to a whole tag of a drawn element: after that it is a plain
        // "{". A half-typed tag or an unknown tag may still be quote text, so it does not count.
        if (streaming && drawnTags.find(lt + 1) < 0) break;
        // Nothing after this point closes an expression of this kind; a later "{" is text too.
        noExpression = Math.min(noExpression, lt);
        text += "{";
        i = lt + 1;
        continue;
      }
      const inner = source.slice(lt + 1, close - 1).trim();
      i = close;
      if (/^\/\*[\s\S]*\*\/$/.test(inner)) {
        report("unsupported_comment", lt);
        continue;
      }
      // A string or number literal is its text, as in JSX; anything else shows as typed.
      const value = parseLiteral(inner);
      if (typeof value === "string" || typeof value === "number") {
        // Escape the text, as flush() decodes entities once more.
        text += String(value).replace(/&/g, "&amp;");
        continue;
      }
      report("unsupported_expression", lt);
      text += source.slice(lt, close);
      continue;
    }
    const scan = scanTag(source, lt);
    if (scan.kind === "partial") {
      // Past the diagnostics cap too: chartPending reads the tag that streams, and the scan
      // stops here, so it is the last one.
      if (streaming) {
        diagnostics.push({ code: "pending_tag", at: lt });
        break;
      }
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
      scan.props.some(
        (prop) =>
          (prop.kind === "bare" || prop.kind === "token") && canonicalProp(tag, prop.name) === null,
      )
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
        voidProp?.kind === "token" ||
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
