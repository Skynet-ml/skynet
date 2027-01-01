/** Finds text in a drawn chat, and tells folded work whether it holds the text. */
import * as React from "react";

/** The text the open find bar looks for. Folded work that holds it opens. */
export const ChatFindContext = React.createContext("");

// One letter is in nearly every step, so it opens no folded work.
const LEAST_FOLDED = 2;
const SKIP =
  ".sr-only, [aria-hidden=true], .katex-mathml, script, style, svg, textarea, input, [hidden]";

/** The pattern for a query: any case, and any white space where the query has a space. */
export function findPattern(query: string): RegExp | null {
  const words = query.trim().split(/\s+/).filter(Boolean);
  if (!words.length) return null;
  return new RegExp(
    words.map((word) => word.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")).join("\\s+"),
    "giu",
  );
}

/** The text values inside a tool call's data, without its keys. */
function texts(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (typeof value === "number") return [String(value)];
  return value && typeof value === "object" ? Object.values(value).flatMap(texts) : [];
}

/** Whether folded data (Markdown text, or a tool call's values) holds the query. */
export function holdsQuery(query: string, ...data: unknown[]): boolean {
  const pattern = query.trim().length < LEAST_FOLDED ? null : findPattern(query);
  if (!pattern) return false;
  // Drawn text has no Markdown marks, so "the **bold** word" must match "the bold word".
  return texts(data).some(
    (text) => text.search(pattern) >= 0 || text.replace(/[*_`~\\]/g, "").search(pattern) >= 0,
  );
}

/** The next place in a list of `total`, around its ends. */
export const stepIndex = (index: number, step: number, total: number) =>
  total ? (index + step + total) % total : -1;

/** Each match of the query in the text that `root` draws, in order. */
export function findRanges(root: Element, query: string): Range[] {
  const pattern = findPattern(query);
  if (!pattern) return [];
  const ranges: Range[] = [];
  const blocks = new Map<Element, Element>();
  /** The nearest element that starts its own line of text. */
  const blockOf = (el: Element): Element => {
    let block = blocks.get(el);
    if (!block) {
      const { display } = getComputedStyle(el);
      const within = el !== root && el.parentElement && /^(inline|contents|$)/.test(display);
      block = within ? blockOf(el.parentElement!) : el;
      blocks.set(el, block);
    }
    return block;
  };
  let block: Element | null = null;
  let text = "";
  let nodes: Array<{ node: Text; from: number }> = [];
  const close = () => {
    for (const match of text.matchAll(pattern)) {
      const end = match.index + match[0].length;
      const first = nodes.findLast(({ from }) => from <= match.index);
      const last = nodes.findLast(({ from }) => from < end);
      if (!first || !last) continue;
      const range = document.createRange();
      range.setStart(first.node, Math.min(match.index - first.from, first.node.length));
      range.setEnd(last.node, Math.min(end - last.from, last.node.length));
      ranges.push(range);
    }
    text = "";
    nodes = [];
  };
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, (node) =>
    node.nodeType === 1 && (node as Element).matches(SKIP)
      ? NodeFilter.FILTER_REJECT
      : NodeFilter.FILTER_ACCEPT,
  );
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === 1) {
      if ((node as Element).tagName === "BR") text += "\n";
      continue;
    }
    const parent = node.parentElement;
    if (!parent) continue;
    const own = blockOf(parent);
    if (own !== block) close();
    block = own;
    nodes.push({ node: node as Text, from: text.length });
    text += node.textContent ?? "";
  }
  close();
  return ranges;
}

/** Bring a match into view inside `box`, through each smaller scroll box around it. */
export function showRange(range: Range, box: HTMLElement): void {
  for (let el = range.startContainer.parentElement; el; el = el.parentElement) {
    const { overflowX, overflowY } = getComputedStyle(el);
    // A long message that shows only its first lines has its "Show more" button beside it.
    if (overflowY === "hidden" && el.scrollHeight > el.clientHeight + 1)
      el.parentElement
        ?.querySelector<HTMLElement>(':scope > button[aria-expanded="false"]')
        ?.click();
    const at = range.getBoundingClientRect();
    const view = el.getBoundingClientRect();
    if (/auto|scroll/.test(overflowY) && (at.top < view.top + 48 || at.bottom > view.bottom - 24))
      el.scrollTop += at.top - view.top - el.clientHeight / 3;
    if (/auto|scroll/.test(overflowX) && (at.left < view.left || at.right > view.right))
      el.scrollLeft += at.left - view.left - el.clientWidth / 3;
    if (el === box) return;
  }
}
