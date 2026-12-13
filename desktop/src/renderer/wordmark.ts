/**
 * The Skynet wordmark for the welcome, sign-in and startup titles; it morphs on the welcome step.
 * The letter shapes are a copy of frontend/src/shared/ui/animated-wordmark.tsx;
 * the renderer has no React, so this file draws the same SVG by hand.
 */

type RectDef = { x: number; y: number; w: number; h: number };
type LetterVariants = { default: string; glyph: RectDef[]; serif: string; sans: string };
type LetterDef = { offset: number; variants: LetterVariants };

const LETTERS: LetterDef[] = [
  {
    offset: 0,
    variants: {
      default:
        "M34.9,92C54,92,69.5,80.5,69.5,61.1C69.5,43,56,30.3,34.9,30.3v13.4c-9.7,0-16.9-4.3-16.9-13.1 c0-8.8,6.2-14,17.4-14c9.2,0,14.7,3.8,16.1,8.8h17C67.2,11.4,54,0,35,0C14.9,0,0.6,12.6,0.6,31c0,18.4,14.9,29.5,34.3,29.5V47.8 c10.3,0,17.4,4.6,17.4,13.7c0,9-7.2,14.1-17.3,14.1c-9.1,0-15.4-4-17.3-9.5H0C2.5,80.6,15.8,92,34.9,92z",
      glyph: [
        { x: 37.8, y: 36.6, w: 22.6, h: 22.6 },
        { x: 10.4, y: 9.1, w: 22.6, h: 22.6 },
        { x: 10.4, y: 64, w: 22.6, h: 22.6 },
      ],
      serif:
        "M34,91.9c-15.2,0-27.8-7.7-31.1-21l11.8-3.7c2.4,12.6,10.8,21,20.8,21c9.4,0,15.7-6.5,15.7-15.8 C51.3,45.8,5.7,55.6,5.7,24.3C5.7,9.8,16.7,0,33.7,0c13.4,0,25.7,7,29.5,19.4l-11.9,3.7C48.7,11.3,40.7,3.7,32,3.7 c-8.8,0-14.8,5.8-14.8,14.4c0,24,46.5,15.8,46.5,47.8C63.7,81.8,52.1,91.9,34,91.9z",
      sans: "M35.3,92c-10.4,0-18.8-2.4-25-7.3C4.1,79.9,0.9,73.3,0.9,65H13c0,5.7,2.1,10,6.2,13c4.1,2.9,9.5,4.4,16.2,4.4 c3,0,5.9-0.3,8.5-0.9c2.6-0.6,4.9-1.6,7-2.8c2.1-1.3,3.7-3,4.9-5.2c1.2-2.2,1.8-4.8,1.8-7.6c0-1.5-0.2-2.8-0.5-4 c-0.4-1.2-0.8-2.2-1.4-3.1c-0.5-0.9-1.4-1.7-2.5-2.5c-1.2-0.8-2.2-1.5-3.3-1.9c-1-0.5-2.5-1.1-4.6-1.7c-2-0.6-3.7-1.1-5.3-1.5 c-1.5-0.4-3.7-0.9-6.5-1.6c-2.2-0.5-4-0.9-5.3-1.3c-1.3-0.3-3-0.8-5-1.4s-3.6-1.1-4.9-1.6c-1.2-0.5-2.7-1.2-4.4-1.9 c-1.6-0.8-3-1.6-4-2.4c-1-0.8-2.1-1.8-3.1-2.9c-1.1-1.2-2-2.4-2.5-3.7c-0.6-1.2-1.1-2.7-1.5-4.3c-0.4-1.7-0.6-3.4-0.6-5.2 c0-7.4,3-13.5,9-18.2c5.9-4.6,13.7-7,23-7c9.8,0,17.8,2.4,24,7.3s9.3,11.3,9.3,19H56c0-5-2-9-6-12.1c-4-3.1-9.2-4.7-15.6-4.7 c-6,0-11,1.4-14.9,4s-5.9,6.4-5.9,11.4c0,1.4,0.2,2.6,0.5,3.7c0.4,1.1,0.8,2.1,1.4,2.9c0.6,0.8,1.4,1.7,2.6,2.4 c1.2,0.7,2.4,1.4,3.4,1.9c1.1,0.5,2.7,1.1,4.7,1.7c2.1,0.6,3.9,1.1,5.5,1.6c1.7,0.4,3.9,0.9,6.8,1.7c2.2,0.5,3.9,0.9,5.1,1.3 c1.2,0.3,2.9,0.7,4.9,1.3c2,0.6,3.6,1.1,4.8,1.6c1.2,0.5,2.5,1.1,4.2,1.9c1.6,0.8,2.9,1.5,3.8,2.4c0.9,0.8,2,1.8,3,2.9 c1.1,1.1,1.9,2.4,2.5,3.7c0.6,1.3,1,2.8,1.4,4.4c0.4,1.7,0.6,3.5,0.6,5.4c0,7.6-3,13.9-8.9,18.9C54.1,89.5,45.9,92,35.3,92z",
    },
  },
  {
    offset: 75,
    variants: {
      default:
        "M 0 2.1 h 22 v 87.9 h -22 Z M 20 52 L 55 2.1 h 22 L 20 62 Z M 36 45 L 65 90 h -25 L 20 50 Z",
      glyph: [
        { x: 0, y: 35, w: 22.6, h: 22.6 },
        { x: 45, y: 2.1, w: 22.6, h: 22.6 },
        { x: 45, y: 68, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 8 2.1 h 18 v 3.8 h -5 v 78.3 h 5 v 3.8 h -18 v -3.8 h 5 v -78.3 h -5 Z M 18 52 L 65 2.1 h 18 v 3.8 L 22 55 Z M 35 40 L 72 86.2 h 10 v 3.8 h -25 L 18 50 Z",
      sans: "M 2 2.1 h 11 v 87.9 h -11 Z M 6 46 L 52 2.1 h 14 L 6 54 Z M 28 35 L 66 90 h -14 L 16 45 Z",
    },
  },
  {
    offset: 155,
    variants: {
      default:
        "M36.8,90 h18.4 V52.9 L83,2.2 h-21.2 l-25,46.9 V90 z M20.7,40.6 h20.7 L20.7,2.2 h-20.7 L20.7,40.6 z",
      glyph: [
        { x: 30.7, y: 35.4, w: 22.2, h: 22.2 },
        { x: 3.7, y: 8.5, w: 22.2, h: 22.2 },
        { x: 57.7, y: 62.5, w: 22.2, h: 22.2 },
      ],
      serif:
        "M26.8,90 v-1.8 c6.9,-0.7 10.2,-2.4 10.2,-9.5 V49.4 l-19.6,-34.1 c-4.4,-7.9 -7.2,-10.4 -12.2,-11.2 V2.2 h31.7 V4 c-8.1,0.7 -8.9,3.1 -4.4,11.1 l16.5,29 l16.4,-29 c4.4,-8 3,-10.5 -6.2,-11.1 V2.2 h23.3 V4 c-5.8,0.8 -8.7,3.3 -13.1,11.1 l-19.4,34.1 v29.3 c0,7.1 3.4,8.8 10.3,9.5 v1.8 L26.8,90 Z",
      sans: "M82.9,2.2 l-32.9,59.5 V90 h-11.5 V61.7 L5.8,2.2 h12.7 L44.3,50 l25.9,-47.8 H82.9 z",
    },
  },
  {
    offset: 245,
    variants: {
      default:
        "M 0 2.1 h 22 v 87.9 h -22 Z M 52 2.1 h 22 v 87.9 h -22 Z M 0 2.1 l 74 87.9 h -22 l -52 -87.9 Z",
      glyph: [
        { x: 0, y: 68, w: 22.6, h: 22.6 },
        { x: 25, y: 35, w: 22.6, h: 22.6 },
        { x: 50, y: 2.1, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 8 2.1 h 18 v 3.8 h -5 v 78.3 h 5 v 3.8 h -18 v -3.8 h 5 v -78.3 h -5 Z M 56 2.1 h 18 v 3.8 h -5 v 78.3 h 5 v 3.8 h -18 v -3.8 h 5 v -78.3 h -5 Z M 13 2.1 H 25 L 69 90 H 57 Z",
      sans: "M 2 2.1 h 11 v 87.9 h -11 Z M 52 2.1 h 11 v 87.9 h -11 Z M 2 2.1 l 61 87.9 h -11 l -50 -87.9 Z",
    },
  },
  {
    offset: 325,
    variants: {
      default: "M 0 2.1 h 62 v 20 h -40 v 14 h 32 v 18 h -32 v 16 h 42 v 20 h -64 Z",
      glyph: [
        { x: 2, y: 2.1, w: 22.6, h: 22.6 },
        { x: 24, y: 35, w: 22.6, h: 22.6 },
        { x: 2, y: 68, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 10 2.1 h 52 v 22 h -3.8 c -1,-8 -4,-12 -12,-12 h -20 v 32 h 16 c 4,0 6,-2 8,-8 h 3.8 v 24 h -3.8 c -2,-6 -4,-8 -8,-8 h -16 v 34 h 22 c 8,0 12,-4 14,-14 h 3.8 v 20 h -60 v -3.8 h 6 v -78.3 h -6 Z",
      sans: "M 2 2.1 h 50 v 10.2 h -39 v 28 h 32 v 10.2 h -32 v 29.3 h 41 v 10.2 h -52 Z",
    },
  },
  {
    offset: 395,
    variants: {
      default: "M27.6,90 L46.9,90 L46.9,19.5 L74.5,19.5 L74.5,2.1 L0,2.1 L0,19.5 L27.6,19.5 Z",
      glyph: [
        { x: 26.4, y: 35.3, w: 21.7, h: 21.7 },
        { x: 52.7, y: 9, w: 21.7, h: 21.7 },
        { x: 0.1, y: 61.7, w: 21.7, h: 21.7 },
      ],
      serif:
        "M71.1,2.1 l3,24 h-1.7 c-2.8,-12.8 -9.3,-20.3 -21.2,-20.3 h-7.3 v73.2 c0,6.6 2.9,8.7 10.7,9.5 v1.8 H20 v-1.8 c7.9,-0.8 10.7,-2.9 10.7,-9.5 V5.8 h-7.3 c-11.8,0 -18.5,7.5 -21.2,20.3 h-1.7 l3,-24 C3.5,2.1 71.1,2.1 71.1,2.1 z",
      sans: "M2,12.3 V2.1 h70.3 v10.2 h-29.4 V90 h-11.5 V12.3 H2 z",
    },
  },
];

const TOTAL_WIDTH = 475;

type PhraseLetter = { width: number; variants: LetterVariants; evenodd?: boolean };

// G and O extend to 0 and 92 like the round S. Their notches follow the angle of the Y arms.
// Only the title uses the cut E and T. Their other variants come from the wordmark.
const EXTRA_LETTERS: Record<string, PhraseLetter> = {
  I: {
    width: 22,
    variants: {
      default: "M 0 2.1 h 22 v 87.9 h -22 Z",
      glyph: [
        { x: 0, y: 2.1, w: 22, h: 22 },
        { x: 0, y: 35, w: 22, h: 22 },
        { x: 0, y: 68, w: 22, h: 22 },
      ],
      serif: "M 0 2.1 h 22 v 3.8 h -6 v 80.3 h 6 v 3.8 h -22 v -3.8 h 6 v -80.3 h -6 Z",
      sans: "M 5.5 2.1 h 11 v 87.9 h -11 Z",
    },
  },
  G: {
    width: 82,
    variants: {
      default:
        "M 41 0 V 17.4 C 27.7 17.4 20 28.5 20 46 C 20 64 28.4 74.6 42 74.6 L 33 91.2 C 12.3 87.8 0 70.8 0 46 C 0 18.7 16.6 0 41 0 Z M 50 0.7 C 66.8 3.4 77.8 13.7 81 29 H 60 C 57.2 21.8 50.9 17.4 41 17.4 Z M 42 92 V 74.6 C 53.6 74.6 61 68 62 58 H 36 L 44.8 41.5 H 82 V 48 C 82 75.4 66.7 92 42 92 Z",
      glyph: [
        { x: 49.8, y: 2.1, w: 22.6, h: 22.6 },
        { x: 9.6, y: 35, w: 22.6, h: 22.6 },
        { x: 49.8, y: 67.4, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 78 21 L 65.8 24.8 C 62.2 11.7 52.9 3.7 40 3.7 C 23.6 3.7 15 20.8 15 43.1 C 15 69.5 26.3 88.3 44.4 88.3 C 51.6 88.3 58.2 85.9 62 82 V 58 C 62 51.3 59.1 49.3 50.2 48.5 V 46.7 H 82 V 48.5 C 76.4 49.3 75 51.3 75 58 V 81 C 67.4 87.5 55.3 92 41.6 92 C 17.8 92 1 73.2 1 46 C 1 18.8 17.9 0 42 0 C 59.3 0 72.9 7.8 78 21 Z",
      sans: "M 80 27 H 68 C 64.6 16 55 9.8 41.2 9.8 C 22.4 9.8 11.6 23.9 11.6 46 C 11.6 68.4 23.1 82.2 41.9 82.2 C 59.1 82.2 69.4 71.4 70 54 H 42 V 43.8 H 81.5 V 49 C 81.5 75.5 66.5 92 41.6 92 C 16.1 92 0 74.1 0 46 C 0 18 16.1 0 41.2 0 C 62.3 0 76.1 10.1 80 27 Z",
    },
  },
  O: {
    width: 84,
    evenodd: true,
    variants: {
      default:
        "M 0 46 C 0 18.6 16.7 0 42 0 V 17.4 C 28.2 17.4 20 28 20 46 C 20 64 28.2 74.6 42 74.6 L 33.1 91.3 C 12.6 87.8 0 70.6 0 46 Z M 84 46 C 84 73.4 67.3 92 42 92 V 74.6 C 55.8 74.6 64 64 64 46 C 64 28 55.8 17.4 42 17.4 L 50.9 0.7 C 71.4 4.2 84 21.4 84 46 Z",
      glyph: [
        { x: 17, y: 9.1, w: 22.6, h: 22.6 },
        { x: 44.4, y: 36.6, w: 22.6, h: 22.6 },
        { x: 17, y: 64, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 42 0 C 66.3 0 82.5 18.9 82.5 46 S 66 92 42 92 S 1.5 73.1 1.5 46 S 18 0 42 0 Z M 39.6 3.7 C 23 3.7 15.5 20.3 15.5 42.5 C 15.5 69.1 26.9 88.3 44.4 88.3 C 61 88.3 68.5 71.7 68.5 49.5 C 68.5 22.9 57.1 3.7 39.6 3.7 Z",
      sans: "M 42 0 C 67.7 0 84 18 84 46 S 67.7 92 42 92 S 0 74 0 46 S 16.3 0 42 0 Z M 42 9.8 C 23.2 9.8 11.6 23.9 11.6 46 S 23.2 82.2 42 82.2 S 72.4 68.1 72.4 46 S 60.8 9.8 42 9.8 Z",
    },
  },
  E: {
    width: 64,
    variants: {
      ...LETTERS[4]!.variants,
      default: "M 0 2.1 H 62 L 51.3 22.1 H 22 V 36 H 54 L 44.4 54 H 22 V 70 H 53.3 L 64 90 H 0 Z",
    },
  },
  // A and R are drawn for "STARTING SKYNET": the stems are 22 wide like K and N,
  // and the A legs lean at the angle of the Y arms.
  A: {
    width: 80,
    variants: {
      default: "M 0 90 L 29 2.1 H 51 L 22 90 Z M 29 2.1 H 51 L 80 90 H 58 Z M 14 72 L 20 54 H 60 L 66 72 Z",
      glyph: [
        { x: 28.7, y: 2.1, w: 22.6, h: 22.6 },
        { x: 6, y: 67.4, w: 22.6, h: 22.6 },
        { x: 51.4, y: 67.4, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 0 90 V 86.2 H 5 L 35 2.1 H 41 L 73 86.2 H 80 V 90 H 55 V 86.2 H 61 L 53 64 H 25 L 17 86.2 H 24 V 90 Z M 27 58 H 51 L 39 25 Z",
      sans: "M 0 90 L 34 2.1 H 46 L 80 90 H 68 L 59 66 H 21 L 12 90 Z M 25 56 H 55 L 40 15 Z",
    },
  },
  R: {
    width: 76,
    variants: {
      default:
        "M 0 2.1 H 44 C 62 2.1 72 12 72 30 C 72 45 64 54 50 57 L 72 90 H 48 L 30 58 H 22 V 90 H 0 Z M 22 20 V 41 H 42 C 48 41 51 37 51 30.5 C 51 24 48 20 42 20 Z",
      glyph: [
        { x: 0, y: 2.1, w: 22.6, h: 22.6 },
        { x: 46, y: 26, w: 22.6, h: 22.6 },
        { x: 46, y: 67.4, w: 22.6, h: 22.6 },
      ],
      serif:
        "M 0 2.1 H 40 C 58 2.1 68 11 68 26 C 68 39 59 47 46 49 L 66 82 C 69 86.2 71 86.2 76 86.2 V 90 H 58 L 34 50 H 21 V 86.2 H 27 V 90 H 0 V 86.2 H 8 V 5.9 H 0 Z M 21 5.9 V 46.2 H 37 C 48 46.2 54 38 54 26 C 54 13 48 5.9 37 5.9 Z",
      sans: "M 2 2.1 H 42 C 58 2.1 68 11 68 27 C 68 41 59 49 46 51 L 70 90 H 57 L 34 51.8 H 13 V 90 H 2 Z M 13 12.3 V 41.6 H 41 C 51 41.6 56.5 36 56.5 27 C 56.5 18 51 12.3 41 12.3 Z",
    },
  },
  T: {
    width: 74.5,
    variants: {
      ...LETTERS[5]!.variants,
      default: "M 0 2.1 H 26.25 V 22.1 H 10.7 Z M 36.95 2.1 H 74.5 L 63.8 22.1 H 48.25 V 90 H 26.25 V 22.1 Z",
    },
  },
};
const WORDMARK_WIDTHS = [70, 77, 83, 74, 64, 74.5];
const LETTER_GAP = 6;
const WORD_GAP = 30;
const VARIANTS = ["default", "glyph", "serif", "sans"] as const;
type Variant = (typeof VARIANTS)[number];
const SVG_NS = "http://www.w3.org/2000/svg";
const MORPH_MS = 250;
const MORPH_FOR_MS = 5000;

function svg<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string | number>): SVGElementTagNameMap[K] {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, String(value));
  return node;
}

function variantNode(variants: LetterVariants, variant: Variant, evenodd = false): SVGElement {
  if (variant !== "glyph") {
    return svg("path", evenodd ? { d: variants[variant], "fill-rule": "evenodd" } : { d: variants[variant] });
  }
  const group = svg("g", {});
  for (const r of variants.glyph) group.append(svg("rect", { x: r.x, y: r.y, width: r.w, height: r.h }));
  return group;
}

type MorphLetter = { nodes: Map<Variant, SVGElement>; current: Variant };

/** Add every variant of one letter to `group`, with only the default variant on. */
function letterNodes(group: SVGGElement, variants: LetterVariants, evenodd = false): MorphLetter {
  const nodes = new Map<Variant, SVGElement>();
  for (const variant of VARIANTS) {
    const node = variantNode(variants, variant, evenodd);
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
  const known = new Map<string, PhraseLetter>(Object.entries(EXTRA_LETTERS));
  "SKYNET".split("").forEach((char, i) => {
    if (!known.has(char)) known.set(char, { width: WORDMARK_WIDTHS[i]!, variants: LETTERS[i]!.variants });
  });
  const root = svg("svg", { fill: "currentColor", "aria-hidden": "true" });
  const letters: MorphLetter[] = [];
  let x = 0;
  for (const [w, word] of phrase.split(" ").entries()) {
    if (w > 0) x += WORD_GAP - LETTER_GAP;
    for (const char of word) {
      const letter = known.get(char)!;
      const group = svg("g", { transform: `translate(${x}, 0)` });
      letters.push(letterNodes(group, letter.variants, letter.evenodd));
      root.append(group);
      x += letter.width + LETTER_GAP;
    }
  }
  root.setAttribute("viewBox", `0 0 ${x - LETTER_GAP} 92`);
  host.replaceChildren(root);
  morphLetters(host, letters);
}
