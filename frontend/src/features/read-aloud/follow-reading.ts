/**
 * Marks the spoken words in the reply on screen, keeps them in view, and
 * starts the reading at a word that the user clicks. The way it follows is
 * that of T3 Code (apps/web/src/speech/readAloudHighlight.ts).
 * Copyright (c) 2026 T3 Tools Inc., MIT License.
 */
import { scrollPane } from "@/shared/ui/agent/collapsible-message";
import type { ReadPlace } from "./reader";
import { matchWords, spokenWords, wordAt } from "./word-match";

const PIECE = "read-aloud-piece";
const WORD = "read-aloud-word";
const HOVER = "read-aloud-hover";
/** The colours of the marks, as in the find bar of the chat. */
export const PAINT = `::highlight(${PIECE}) { background-color: rgba(160, 120, 70, 0.16); }
::highlight(${HOVER}) { background-color: rgba(160, 120, 70, 0.32); }
::highlight(${WORD}) { background-color: rgba(160, 120, 70, 0.55); }`;

const SKIP =
  ".sr-only, [aria-hidden=true], .katex, button, script, style, svg, textarea, input, [hidden]";
/** A click there has its own action. */
const ACTIVE = "a, button, input, textarea, select, summary, [role=button], [contenteditable=true]";
const SCROLL_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);
const PAUSE_MS = 3_000;

interface Shown {
  node: Text;
  from: number;
  to: number;
}

function shownWords(root: Element, skipCode: boolean): Shown[] {
  const skip = skipCode ? `${SKIP}, .md-code` : SKIP;
  const walker = document.createTreeWalker(
    root,
    NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
    (node) =>
      node.nodeType === 1 && (node as Element).matches(skip)
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  );
  const words: Shown[] = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType !== 3) continue;
    for (const match of (node.textContent ?? "").matchAll(/\S+/g))
      words.push({ node: node as Text, from: match.index, to: match.index + match[0].length });
  }
  return words;
}

function rangeOf(first: Shown, last: Shown): Range {
  const range = document.createRange();
  range.setStart(first.node, first.from);
  range.setEnd(last.node, last.to);
  return range;
}

function paint(name: string, range: Range | null): void {
  if (typeof Highlight === "undefined" || !CSS.highlights) return;
  if (range) CSS.highlights.set(name, new Highlight(range));
  else CSS.highlights.delete(name);
}

function caretAt(event: MouseEvent): { node: Node; offset: number } | null {
  const range = document.caretRangeFromPoint?.(event.clientX, event.clientY);
  return range ? { node: range.startContainer, offset: range.startOffset } : null;
}

/** Follow the reading in `root`; the result scrolls to the word now, or ends the following. */
export function followReading(
  root: Element,
  skipCode: boolean,
  source: {
    place: () => ReadPlace;
    onPlace: (listener: () => void) => () => void;
    seek: (piece: number, char: number) => void;
  },
): { show: () => boolean; end: () => void } {
  let pieces: ReadPlace["pieces"] | null = null;
  let spoken: ReturnType<typeof spokenWords> = [];
  let shown: Shown[] = [];
  let pairs: Array<number | null> = [];
  let target: Range | null = null;
  let scrolledAt: number | null = null;
  const pane = root instanceof HTMLElement ? scrollPane(root) : null;

  /** Pair the words again after a new reading, or after the reply was drawn again. */
  const align = () => {
    const place = source.place();
    if (pieces === place.pieces && shown.every(({ node }) => node.isConnected)) return;
    pieces = place.pieces;
    spoken = spokenWords(pieces);
    shown = shownWords(root, skipCode);
    pairs = matchWords(
      spoken.map(({ text }) => text),
      shown.map(({ node, from, to }) => (node.textContent ?? "").slice(from, to)),
    );
  };
  const wordRange = (index: number): Range | null => {
    const word = shown[pairs[index] ?? -1];
    return word ? rangeOf(word, word) : null;
  };

  const scroll = (force: boolean) => {
    const rect = target?.getBoundingClientRect?.();
    if (!pane || !rect || (!rect.width && !rect.height)) return;
    const view = pane.getBoundingClientRect();
    if (scrolledAt !== null && !force) {
      if (performance.now() - scrolledAt < PAUSE_MS) return;
      // Never pull the user back. The following starts again when the word is in view.
      if (rect.bottom < view.top || rect.top > view.bottom) return;
    }
    scrolledAt = null;
    const [top, bottom] = [view.top + view.height * 0.2, view.top + view.height * 0.8];
    if (!force && rect.top >= top && rect.bottom <= bottom) return;
    pane.scrollBy({
      top: rect.top - (view.top + view.height * 0.35),
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
  };

  const draw = () => {
    align();
    const place = source.place();
    const inPiece = spoken.flatMap(({ piece }, index) => {
      const word = piece === place.piece ? shown[pairs[index] ?? -1] : undefined;
      return word ? [word] : [];
    });
    const [first, last] = [inPiece[0], inPiece.at(-1)];
    const block = first && last ? rangeOf(first, last) : null;
    const word = wordRange(wordAt(spoken, place));
    paint(PIECE, block);
    paint(WORD, word);
    target = word ?? block;
    scroll(false);
  };

  /** The spoken word under the pointer. */
  const spokenAt = (event: MouseEvent): number => {
    const element = event.target instanceof Element ? event.target : null;
    if (!element || element.closest(ACTIVE)) return -1;
    const caret = caretAt(event);
    if (!caret) return -1;
    align();
    const at = shown.findIndex(
      ({ node, from, to }) => node === caret.node && from <= caret.offset && caret.offset <= to,
    );
    return at < 0 ? -1 : pairs.indexOf(at);
  };
  const onClick = (event: Event) => {
    // The end of a text selection is also a click.
    if (event.defaultPrevented || !(window.getSelection()?.isCollapsed ?? true)) return;
    const word = spoken[spokenAt(event as MouseEvent)];
    if (!word) return;
    scrolledAt = null;
    source.seek(word.piece, word.char);
  };
  const onMove = (event: Event) => paint(HOVER, wordRange(spokenAt(event as MouseEvent)));
  const clearHover = () => paint(HOVER, null);
  const onUserScroll = () => {
    scrolledAt = performance.now();
  };
  const onKey = (event: KeyboardEvent) => {
    if (SCROLL_KEYS.has(event.key)) onUserScroll();
  };
  const onPress = (event: Event) => {
    // A drag of the scroll bar starts on the pane itself.
    if (event.target === pane) onUserScroll();
  };

  const passive = { passive: true };
  root.addEventListener("click", onClick);
  root.addEventListener("pointermove", onMove, passive);
  root.addEventListener("pointerleave", clearHover);
  pane?.addEventListener("wheel", onUserScroll, passive);
  pane?.addEventListener("touchmove", onUserScroll, passive);
  pane?.addEventListener("keydown", onKey);
  pane?.addEventListener("pointerdown", onPress);
  const unwatch = source.onPlace(draw);
  draw();
  return {
    show: () => {
      scroll(true);
      return Boolean(pane && target);
    },
    end: () => {
      unwatch();
      root.removeEventListener("click", onClick);
      root.removeEventListener("pointermove", onMove);
      root.removeEventListener("pointerleave", clearHover);
      pane?.removeEventListener("wheel", onUserScroll);
      pane?.removeEventListener("touchmove", onUserScroll);
      pane?.removeEventListener("keydown", onKey);
      pane?.removeEventListener("pointerdown", onPress);
      for (const name of [PIECE, WORD, HOVER]) paint(name, null);
    },
  };
}
