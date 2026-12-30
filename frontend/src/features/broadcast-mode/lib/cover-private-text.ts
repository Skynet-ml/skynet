import { findPrivateText } from "./private-text";

const NAME = "private-text";
const FIELD = "data-private-text";
const WHOLE = "data-private-block";
const BLOCK = "p, li, td, th, h1, h2, h3, h4, h5, h6, blockquote, pre, .cm-line";

// The gray works on the light and the dark theme. A field cannot hold a highlight, so it shows dots.
const STYLE = `
::highlight(${NAME}) { color: transparent; background-color: #808080; text-shadow: none; }
:is(input, textarea)[${FIELD}] { -webkit-text-security: disc; }
[${WHOLE}] { clip-path: inset(50%); pointer-events: none; }
@media (forced-colors: active) { ::highlight(${NAME}) { forced-color-adjust: none; } }`;

const isElement = (node: Node | null): node is Element => node?.nodeType === Node.ELEMENT_NODE;

/** The text of one block with its text nodes. A key can be split over several of them. */
function readText(root: Element) {
  const inBlock = root.matches(BLOCK);
  const parts: Array<{ node: Node; start: number }> = [];
  let text = "";
  const collect = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      parts.push({ node, start: text.length });
      text += node.nodeValue ?? "";
    } else if (node !== root && isElement(node) && (!inBlock || node.matches(BLOCK))) {
      text += "\n";
    } else {
      node.childNodes.forEach(collect);
    }
  };
  collect(root);
  return { text, parts };
}

/**
 * Covers each private detail in a window until the returned function runs. It only paints over
 * the text: the page, what the user copies and what they send stay the same.
 *
 * A browser without the CSS Custom Highlight API cannot paint over a part of a text. There, each
 * block with a private detail is hidden as a whole, so the detail never shows.
 */
export function coverPrivateText(doc: Document): () => void {
  const view = doc.defaultView as (Window & typeof globalThis) | null;
  if (!view) return () => {};
  const registry = typeof view.Highlight === "function" ? view.CSS?.highlights : undefined;
  const cover = registry ? new view.Highlight() : null;
  if (cover) {
    cover.priority = 1000;
    registry?.set(NAME, cover);
  }
  const sheet = new view.CSSStyleSheet();
  sheet.replaceSync(STYLE);
  doc.adoptedStyleSheets.push(sheet);

  const painted = new Map<Element, StaticRange[]>();
  const waiting = new Set<Element>();

  const clear = (root: Element) => {
    painted.get(root)?.forEach((range) => cover?.delete(range));
    painted.delete(root);
  };
  const queue = (parent: Node | null) => {
    if (isElement(parent) && !parent.matches("script, style")) {
      waiting.add(parent.closest(BLOCK) ?? parent);
    }
  };
  const checkField = (node: EventTarget | null) => {
    if (node instanceof view.HTMLInputElement || node instanceof view.HTMLTextAreaElement) {
      node.toggleAttribute(FIELD, findPrivateText(node.value).length > 0);
    }
  };
  const visit = (root: Node) => {
    const walker = doc.createTreeWalker(root, view.NodeFilter.SHOW_TEXT | view.NodeFilter.SHOW_ELEMENT);
    for (let node: Node | null = root; node; node = walker.nextNode()) {
      if (node.nodeType === Node.TEXT_NODE) queue(node.parentNode);
      else if (isElement(node)) {
        if (painted.has(node)) waiting.add(node);
        checkField(node);
      }
    }
  };
  const paint = () => {
    for (const root of waiting) {
      clear(root);
      if (!root.isConnected) continue;
      const { text, parts } = readText(root);
      if (!cover) {
        root.toggleAttribute(WHOLE, findPrivateText(text).length > 0);
        continue;
      }
      const ranges = findPrivateText(text).flatMap(([start, end]) =>
        parts.flatMap(({ node, start: offset }) => {
          const from = Math.max(0, start - offset);
          const to = Math.min(node.nodeValue?.length ?? 0, end - offset);
          if (from >= to) return [];
          return new view.StaticRange({
            startContainer: node,
            startOffset: from,
            endContainer: node,
            endOffset: to,
          });
        }),
      );
      if (ranges.length === 0) continue;
      ranges.forEach((range) => cover.add(range));
      painted.set(root, ranges);
    }
    waiting.clear();
  };

  // The callback runs before the browser paints, so new text never shows uncovered.
  const observer = new view.MutationObserver((changes) => {
    for (const { type, target, addedNodes, removedNodes } of changes) {
      if (type === "characterData") queue(target.parentNode);
      else if (type === "childList") {
        queue(target);
        removedNodes.forEach(visit);
        addedNodes.forEach(visit);
      }
      checkField(target);
    }
    paint();
  });
  const onInput = (event: Event) => checkField(event.target);

  visit(doc.body);
  paint();
  observer.observe(doc.body, {
    subtree: true,
    childList: true,
    characterData: true,
    attributeFilter: ["value", "type"],
  });
  doc.addEventListener("input", onInput, true);
  // Code that runs on blur can put a value back in a field without an input event.
  doc.addEventListener("focusout", onInput);

  return () => {
    observer.disconnect();
    doc.removeEventListener("input", onInput, true);
    doc.removeEventListener("focusout", onInput);
    doc.querySelectorAll(`[${FIELD}]`).forEach((field) => field.removeAttribute(FIELD));
    doc.querySelectorAll(`[${WHOLE}]`).forEach((block) => block.removeAttribute(WHOLE));
    doc.adoptedStyleSheets = doc.adoptedStyleSheets.filter((other) => other !== sheet);
    registry?.delete(NAME);
  };
}
