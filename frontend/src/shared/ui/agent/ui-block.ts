/**
 * The parser of a chat answer's ```ui block: small tag markup that the chat
 * draws with a fixed set of components.
 *
 * It reads the half-typed text of a streaming reply too. A tag that is not
 * complete yet waits for its ">", an unclosed tag closes at the end, and a tag
 * or attribute outside the fixed set stays plain text. It never throws and
 * never runs code: the result is data that the view draws as React elements.
 */

/** Each tag the chat draws, with the attributes it reads. */
export const UI_TAGS = {
  stack: [],
  row: [],
  text: ["tone"],
  stat: ["label", "value", "delta"],
  table: [],
  tr: [],
  th: [],
  td: [],
  list: ["ordered"],
  item: [],
  progress: ["label", "value", "max"],
  badge: ["tone"],
  button: ["copy"],
} as const satisfies Record<string, readonly string[]>;

export type UiTag = keyof typeof UI_TAGS;

export interface UiElement {
  kind: "element";
  tag: UiTag;
  attrs: Record<string, string>;
  children: UiNode[];
  /** The source closed this element: by its own closing tag, or as a self-closing tag. */
  closed: boolean;
}

export interface UiText {
  kind: "text";
  text: string;
}

export type UiNode = UiElement | UiText;

// A model that loops can write a block without end; past these limits the
// rest shows as text, so one reply cannot draw an unbounded tree.
const MAX_DEPTH = 8;
const MAX_ELEMENTS = 400;

const ENTITIES: Record<string, string> = { lt: "<", gt: ">", amp: "&", quot: '"', apos: "'" };

/** Replace the five XML entities; any other "&" stays as typed. */
function decode(text: string): string {
  return text.replace(/&(lt|gt|amp|quot|apos);/g, (_, name: string) => ENTITIES[name] ?? "");
}

function isUiTag(name: string): name is UiTag {
  return Object.hasOwn(UI_TAGS, name);
}

const TAG =
  /^<(\/?)([a-zA-Z][\w-]*)((?:\s+[a-zA-Z_][\w-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'))?)*)\s*(\/?)>/;
const ATTR = /([a-zA-Z_][\w-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'))?/g;

/** The allowed attributes of `tag` in `raw`; a bare name reads as "true". */
function readAttrs(tag: UiTag, raw: string): Record<string, string> {
  const allowed: readonly string[] = UI_TAGS[tag];
  const attrs: Record<string, string> = {};
  for (const match of raw.matchAll(ATTR)) {
    const name = match[1]?.toLowerCase() ?? "";
    if (allowed.includes(name)) attrs[name] = decode(match[2] ?? match[3] ?? "true");
  }
  return attrs;
}

// An unclosed quote may only end the text. An optional closing quote let the
// words inside a quote also read as attributes, which made this check quadratic.
const PARTIAL_TAG =
  /^<\/?(?:[a-zA-Z][\w-]*(?:\s+[a-zA-Z_][\w-]*(?:\s*=\s*(?:"[^"]*(?:"|$)|'[^']*(?:'|$))?)?)*\s*\/?)?$/;

// A fence opens with 3 or more marks, and its closing run of the same length
// streams in one mark at a time. A run that closes the fence ends `streaming`,
// so while streaming, a last line of marks only may still be that closing run.
const HALF_FENCE = /(?:^|\n)[ \t]{0,3}(?:`+|~+)$/;

/** Whether `rest` (from a "<") may still grow into a complete tag as more text streams in. */
function mayBecomeTag(rest: string): boolean {
  return PARTIAL_TAG.test(rest);
}

/**
 * Parse the markup of one ui block into a tree.
 *
 * Args:
 *   source: The block's text, complete or cut anywhere while it streams.
 *   streaming: The text may still grow, so a half-typed tag at its end is held back.
 *
 * Returns:
 *   The top-level nodes. Text between tags keeps its words; whitespace-only text drops.
 */
export function parseUiBlock(source: string, streaming = false): UiNode[] {
  // The fence's closing ``` arrives one mark at a time; its first marks are not text.
  if (streaming) source = source.replace(HALF_FENCE, "");
  const root: UiElement = { kind: "element", tag: "stack", attrs: {}, children: [], closed: false };
  const stack: UiElement[] = [root];
  let elements = 0;
  // Opening tags past the limits that showed as text, so their closing tags show as text too.
  const textOpen = new Map<string, number>();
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
    if (kept.trim()) stack[stack.length - 1]?.children.push({ kind: "text", text: decode(kept) });
    text = "";
  };
  let i = 0;
  while (i < source.length) {
    const lt = source.indexOf("<", i);
    if (lt < 0) {
      text += source.slice(i);
      break;
    }
    text += source.slice(i, lt);
    const rest = source.slice(lt);
    const match = TAG.exec(rest);
    if (!match) {
      if (streaming && mayBecomeTag(rest)) break;
      text += "<";
      i = lt + 1;
      continue;
    }
    const [whole, closing, rawName, rawAttrs, selfClosing] = match;
    const name = (rawName ?? "").toLowerCase();
    i = lt + whole.length;
    if (!isUiTag(name)) {
      text += whole;
      continue;
    }
    if (!closing && (stack.length > MAX_DEPTH || elements >= MAX_ELEMENTS)) {
      if (!selfClosing) textOpen.set(name, (textOpen.get(name) ?? 0) + 1);
      text += whole;
      continue;
    }
    const pending = textOpen.get(name) ?? 0;
    if (closing && pending > 0) {
      textOpen.set(name, pending - 1);
      text += whole;
      continue;
    }
    flush();
    if (closing) {
      const at = stack.findLastIndex((el, index) => index > 0 && el.tag === name);
      if (at > 0) {
        stack[at]!.closed = true;
        stack.length = at;
      }
      continue;
    }
    const element: UiElement = {
      kind: "element",
      tag: name,
      attrs: readAttrs(name, rawAttrs ?? ""),
      children: [],
      closed: Boolean(selfClosing),
    };
    elements += 1;
    stack[stack.length - 1]?.children.push(element);
    if (!selfClosing) stack.push(element);
  }
  flush();
  return root.children;
}

/** The plain text inside `node`: what a button shows, and what it sends or copies. */
export function uiText(node: UiNode): string {
  return node.kind === "text" ? node.text : node.children.map(uiText).join("").trim();
}
