/**
 * The Skynet wordmark for the welcome, sign-in and startup titles; it morphs on the welcome step.
 * The letter shapes come from frontend/src/shared/ui/wordmark-alphabet.ts;
 * the renderer has no React, so this file draws the same SVG by hand.
 */

import {
  ALPHABET,
  KERNING,
  LETTER_GAP,
  LETTERS,
  type LetterVariants,
  TOTAL_WIDTH,
  VARIANT_NAMES as VARIANTS,
  WORD_GAP,
} from "../../../frontend/src/shared/ui/wordmark-alphabet";

type Variant = (typeof VARIANTS)[number];
const SVG_NS = "http://www.w3.org/2000/svg";
const MORPH_MS = 250;
const MORPH_FOR_MS = 5000;

function svg<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string | number>): SVGElementTagNameMap[K] {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, String(value));
  return node;
}

function variantNode(variants: LetterVariants, variant: Variant): SVGElement {
  if (variant !== "glyph") {
    return svg("path", { d: variants[variant] });
  }
  const group = svg("g", {});
  for (const r of variants.glyph) group.append(svg("rect", { x: r.x, y: r.y, width: r.w, height: r.h }));
  return group;
}

type MorphLetter = { nodes: Map<Variant, SVGElement>; current: Variant };

/** Add every variant of one letter to `group`, with only the default variant on. */
function letterNodes(group: SVGGElement, variants: LetterVariants): MorphLetter {
  const nodes = new Map<Variant, SVGElement>();
  for (const variant of VARIANTS) {
    const node = variantNode(variants, variant);
    node.classList.add("wordmark-variant");
    node.classList.toggle("is-on", variant === "default");
    nodes.set(variant, node);
    group.append(node);
  }
  return { nodes, current: "default" };
}

/**
 * Morph 2 or 3 random letters every tick for the first 5 seconds that `host`
 * shows, as the web wordmark does, then show the default letters.
 */
function morphLetters(host: HTMLElement, letters: MorphLetter[]): void {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let ticks = 0;
  const timer = window.setInterval(() => {
    // Count only the ticks while the host shows; its step can open later.
    // A host taken out of the page for good (the startup title) stops here.
    if (!host.isConnected) return settle();
    if (host.offsetParent === null) return;
    if (++ticks > MORPH_FOR_MS / MORPH_MS) return settle();
    const pool = letters.slice();
    for (let n = Math.min(pool.length, 2 + Math.floor(Math.random() * 2)); n > 0; n--) {
      const letter = pool.splice(Math.floor(Math.random() * pool.length), 1)[0]!;
      const others = VARIANTS.filter((v) => v !== letter.current);
      const next = others[Math.floor(Math.random() * others.length)]!;
      letter.nodes.get(letter.current)!.classList.remove("is-on");
      letter.nodes.get(next)!.classList.add("is-on");
      letter.current = next;
    }
  }, MORPH_MS);
  const settle = () => {
    window.clearInterval(timer);
    for (const letter of letters) {
      letter.nodes.get(letter.current)!.classList.remove("is-on");
      letter.nodes.get("default")!.classList.add("is-on");
    }
  };
}

/**
 * Draw the wordmark into `host` and morph 2 or 3 random letters every tick for
 * the first 5 seconds, as the web wordmark does, then show the fixed wordmark.
 * With `morph` false, or with reduced motion, the letters stay still.
 */
export function mountWordmark(host: HTMLElement, morph = true): void {
  const root = svg("svg", { viewBox: `0 0 ${TOTAL_WIDTH} 92`, fill: "currentColor", "aria-hidden": "true" });
  const letters = LETTERS.map((letter) => {
    const group = svg("g", { transform: `translate(${letter.offset}, 0)` });
    root.append(group);
    return letterNodes(group, letter.variants);
  });
  host.replaceChildren(root);
  if (morph) morphLetters(host, letters);
}

/**
 * Draw an uppercase phrase in the wordmark letters (for example "SIGN IN TO SKYNET").
 * The letters morph like the wordmark for the first 5 seconds that the phrase shows.
 */
export function mountWordmarkPhrase(host: HTMLElement, phrase: string): void {
  const root = svg("svg", { fill: "currentColor", "aria-hidden": "true" });
  const letters: MorphLetter[] = [];
  let x = 0;
  for (const [w, word] of phrase.split(" ").entries()) {
    if (w > 0) x += WORD_GAP - LETTER_GAP;
    for (let i = 0; i < word.length; i++) {
      const char = word[i]!;
      const letter = ALPHABET[char]!;
      const group = svg("g", { transform: `translate(${x}, 0)` });
      letters.push(letterNodes(group, letter.variants));
      root.append(group);
      x += letter.width + LETTER_GAP + (KERNING[word.slice(i, i + 2)] ?? 0);
    }
  }
  root.setAttribute("viewBox", `0 0 ${x - LETTER_GAP} 92`);
  host.replaceChildren(root);
  morphLetters(host, letters);
}
