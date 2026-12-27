/**
 * Text in square pixels, for the offline game and the page round it. The words stay on the
 * page for a screen reader; an SVG next to them shows them. No framework, so that the web app
 * and the Mac window share it.
 *
 * Latin, Cyrillic and Hebrew letters are our own drawings. Scripts whose letters join, stack
 * or run into the thousands come from the font of the page: a whole line is shaped small and
 * then cut to full pixels.
 */

// One character for each row from the top: a base 32 number whose five bits are the pixels
// from left to right. Seven rows stand on the baseline and two more hang below it. A "^"
// starts one row higher.
const GLYPHS: Record<string, string> = {
  A: "ehhvhhh", B: "uhhuhhu", C: "ehggghe", D: "uhhhhhu", E: "vgguggv", F: "vgguggg", G: "ehgnhhf",
  H: "hhhvhhh", I: "s88888s", J: "72222ic", K: "hikokih", L: "ggggggv", M: "hrllhhh", N: "hhpljhh",
  O: "ehhhhhe", P: "uhhuggg", Q: "ehhhlid", R: "uhhukih", S: "fgge11u", T: "v444444", U: "hhhhhhe",
  V: "hhhhha4", W: "hhhllla", X: "hha4ahh", Y: "hhha444", Z: "v1248gv",
  a: "00e1fhf", b: "ggmphhu", c: "00ehghe", d: "11djhhf", e: "00ehvge", f: "68s8888", g: "00fhhhf1e",
  h: "ggmphhh", i: "g0ggggg", j: "4044444k8", k: "ggikoki", l: "gggggg8", m: "00qllll", n: "00mphhh",
  o: "00ehhhe", p: "00uhhhugg", q: "00fhhhf11", r: "00moggg", s: "00fge1u", t: "88s8886", u: "00hhhjd",
  v: "00hhha4", w: "00hhlla", x: "00ha4ah", y: "00hhhhf1e", z: "00v248v", ı: "00ggggg", ß: "ciikiik",
  œ: "00alngb", æ: "00a5fkf",
  0: "ehjlphe", 1: "4c4444e", 2: "eh1248v", 3: "v2421he", 4: "26aiv22", 5: "vgu11he", 6: "68guhhe",
  7: "v124888", 8: "ehhehhe", 9: "ehhf12c",
  Б: "vgguhhu", Г: "vgggggg", Д: "6aaaaavh", Ж: "lle4ell", З: "eh161he", И: "hhjlphh", Л: "799999h",
  П: "vhhhhhh", У: "hhhf11e", Ф: "4ellle4", Ц: "iiiiiiv1", Ч: "hhhf111", Ш: "llllllv", Щ: "llllllv1",
  Ъ: "o88e99e", Ы: "hhhpllp", Ь: "ggguhhu", Э: "eh171he", Ю: "illtlli", Я: "fhhf59h", Є: "ehgsghe",
  Ґ: "1vggggg",
  б: "1eguhhe", в: "00uhuhu", г: "00ugggg", д: "006aaavh", ж: "00le4el", з: "00eh6he", и: "00hjlph",
  к: "00ikoki", л: "007999h", м: "00hrlhh", н: "00hhvhh", п: "00vhhhh", т: "00v4444", ф: "44ellle44",
  ц: "00iiiiv1", ч: "00hhf11", ш: "00llllv", щ: "00llllv1", ъ: "00o8e9e", ы: "00hhplp", ь: "00ggsis",
  э: "00u171u", ю: "00iltli", я: "00fhf9h", є: "00fgsgf", ґ: "01vgggg",
  א: "0h9dmih", ב: "0u2222v", ג: "0c444ci", ד: "0v22222", ה: "0v1hhhh", ו: "0o88888", ז: "0s88888",
  ח: "0vhhhhh", ט: "0nlhhhv", י: "0o88", כ: "0u1111u", ך: "0u1111111", ל: "^ggv11244", מ: "0m9hhhn",
  ם: "0vhhhhv", נ: "0c4444s", ן: "0o8888888", ס: "0vhhhae", ע: "0hhh9as", פ: "0uhp11u", ף: "0uhp11111",
  צ: "0hic42v", ץ: "0hikogggg", ק: "0v1hhikgg", ר: "0u11111", ש: "0lllllv", ת: "0v9999p",
  ".": "000000g", ",": "000000gg", ":": "000g00g", ";": "000g00gg", "!": "ggggg0g", "¡": "g0ggggg",
  "?": "eh12404", "¿": "4048ghe", "'": "gg", '"': "kk", "-": "0000s", "–": "0000u", "/": "1122488",
  "(": "48ggg84", ")": "g84448g", "+": "0044v44", "&": "8kk8lid", "%": "pq248mj", _: "000000v",
};

// Letters that look the same in two alphabets.
const TWINS: Record<string, string> = Object.fromEntries(
  Array.from("АAВBЕEКKМMНHОOРPСCТTХXІIЅSаaеeоoрpсcуyхxіi’'‘'“\"”\"״\"׳'־-").reduce<string[][]>(
    (pairs, letter, i, all) => (i % 2 ? pairs : [...pairs, [letter, all[i + 1]!]]),
    [],
  ),
);

// Accents over a letter, in two rows, and the cedilla under it.
const MARKS: Record<string, string> = {
  "\u0300": "g8", "\u0301": "8g", "\u0302": "8k", "\u0303": "ak", "\u0306": "k8", "\u0307": "0g",
  "\u0308": "0k", "\u030a": "88", "\u0327": "8g",
};
const CEDILLA = "\u0327";

type Run = readonly [x: number, y: number, length: number];
type Bitmap = { runs: Run[]; width: number };

/** The pixels of some rows as runs, moved to the left edge, or not for figures of one width. */
function bitmapOf(rows: string, top = 0, even = false): Bitmap {
  const lines = Array.from(rows, (row) => parseInt(row, 32).toString(2).padStart(5, "0"));
  const left = even ? 0 : Math.min(...lines.map((line) => line.indexOf("1")).filter((x) => x >= 0));
  const runs = lines.flatMap((line, y) =>
    Array.from(line.matchAll(/1+/g), (hit): Run => [hit.index - left, top + y, hit[0].length]),
  );
  return { runs, width: even ? 5 : Math.max(...runs.map(([x, , length]) => x + length)) };
}

const glyphs = new Map<string, Bitmap | null>();

/** One letter with its accents, or null for a letter that we did not draw. */
function glyphOf(letter: string, even = false): Bitmap | null {
  const key = even ? `=${letter}` : letter;
  const known = glyphs.get(key);
  if (known !== undefined) return known;
  const [first = "", ...marks] = letter.normalize("NFD");
  let base = TWINS[first] ?? first;
  if (base === "i" && marks.length > 0) base = "ı";
  const rows = GLYPHS[base];
  let glyph: Bitmap | null = null;
  if (rows && marks.every((mark) => MARKS[mark])) {
    const high = rows.startsWith("^");
    glyph = bitmapOf(high ? rows.slice(1) : rows, high ? -1 : 0, even);
    const top = Math.min(...glyph.runs.map(([, y]) => y));
    for (const mark of marks) {
      const accent = bitmapOf(MARKS[mark]!, mark === CEDILLA ? 7 : top - 3);
      const shift = Math.floor((glyph.width - accent.width) / 2);
      glyph.runs.push(...accent.runs.map(([x, y, length]): Run => [x + shift, y, length]));
    }
  }
  glyphs.set(key, glyph);
  return glyph;
}

const letters = new Intl.Segmenter(undefined, { granularity: "grapheme" });
const lettersOf = (text: string) => Array.from(letters.segment(text), ({ segment }) => segment);
const SPACE = 3;
const WIDEST = 5;

/**
 * A line of drawn letters, each `pitch` pixels after the last one, or side by side. Hebrew
 * runs from right to left round its Latin words and numbers.
 */
function drawnLine(text: string, pitch = 0): Bitmap {
  const order = /[\u0590-\u05ff]/.test(text)
    ? lettersOf(text).reverse().join("").replace(/[\p{sc=Latin}\d]+(-[\p{sc=Latin}\d]+)*/gu, (run) => lettersOf(run).reverse().join(""))
    : text;
  const runs: Run[] = [];
  let at = 0;
  for (const letter of lettersOf(order)) {
    const glyph = glyphOf(letter);
    if (glyph) {
      const left = pitch ? at + Math.floor((WIDEST - glyph.width) / 2) : at;
      runs.push(...glyph.runs.map(([x, y, length]): Run => [left + x, y, length]));
    }
    at += pitch || (glyph?.width ?? SPACE) + 1;
  }
  return { runs, width: Math.max(0, pitch ? at - pitch + WIDEST : at - 1) };
}

/**
 * How a script is cut to pixels: the size of its letters, a stretch that keeps dots apart, the
 * weight, the line, the part of a pixel that ink must cover, and for a script on a baseline
 * how far that line moves to meet the pixels.
 */
type Cut = {
  script: RegExp;
  em: number;
  wide: number;
  weight: number;
  line: number;
  ink: number;
  rise?: number;
};

const CJK = /[\p{sc=Han}\p{sc=Hiragana}\p{sc=Katakana}]/u;
const CUTS: readonly Cut[] = [
  { script: /\p{sc=Arabic}/u, em: 18, wide: 1.1, weight: 400, line: 26, ink: 0.5, rise: 0.25 },
  { script: /\p{sc=Devanagari}/u, em: 18, wide: 1.08, weight: 400, line: 26, ink: 0.5, rise: 0.5 },
  { script: /\p{sc=Hangul}/u, em: 16, wide: 1, weight: 300, line: 23, ink: 0.42 },
  { script: CJK, em: 16, wide: 1, weight: 300, line: 23, ink: 0.42 },
];
const cutOf = (text: string) => CUTS.find(({ script }) => script.test(text));

let sheet: CanvasRenderingContext2D | null = null;
const words = new Map<string, Bitmap>();
const PAD = 4;
const PHASES = [0, 0.25, 0.5, 0.75];

// The small ring that tells ペ from べ is too fine to cut: it is drawn, on a clear place.
const RING_MARK = "\u309a";
const RING = ["    ", " ## ", "#  #", "#  #", " ## "];
const RING_AT = [11, -15] as const;

/** Cut one shaped word to pixels, at the place on the grid where its strokes are the sharpest. */
function cutWord(word: string, cut: Cut, font: string, rtl: boolean): Bitmap {
  const key = `${font} ${word}`;
  const known = words.get(key);
  if (known) return known;
  const ringed = word.normalize("NFD").endsWith(RING_MARK);
  const ink = ringed ? word.normalize("NFD")[0]! : word;
  const ctx = (sheet ??= document.createElement("canvas").getContext("2d", { willReadFrequently: true })!);
  const face = `${cut.weight} ${cut.em}px ${font}`;
  ctx.font = face;
  const advance = Math.round(ctx.measureText(word).width * cut.wide);
  const width = advance + 2 * PAD;
  const height = cut.em * 2;
  const base = Math.round(cut.em * 1.4);
  // A new size clears the canvas and its settings.
  ctx.canvas.width = width;
  ctx.canvas.height = height;
  ctx.font = face;
  ctx.direction = rtl ? "rtl" : "ltr";
  ctx.textAlign = "left";
  let best = new Uint8ClampedArray();
  let sharpest = -1;
  for (const dy of cut.rise === undefined ? PHASES : [cut.rise]) {
    for (const dx of PHASES) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.setTransform(cut.wide, 0, 0, 1, PAD + dx - 0.5, base + dy - 0.5);
      ctx.fillText(ink, 0, 0);
      const { data } = ctx.getImageData(0, 0, width, height);
      let sharp = 0;
      for (let at = 3; at < data.length; at += 4) sharp += (data[at]! / 255) ** 2;
      if (sharp > sharpest) [best, sharpest] = [data, sharp];
    }
  }
  if (ringed) {
    RING.forEach((row, y) =>
      Array.from(` ${row}`).forEach((cell, x) => {
        best[((base + RING_AT[1] + y) * width + PAD + RING_AT[0] - 1 + x) * 4 + 3] = cell === "#" ? 255 : 0;
      }),
    );
  }
  const runs: Run[] = [];
  for (let y = 0; y < height; y++) {
    for (let x = 0, start = -1; x <= width; x++) {
      const on = x < width && best[(y * width + x) * 4 + 3]! > cut.ink * 255;
      if (on && start < 0) start = x;
      if (!on && start >= 0) {
        // Row 7 is the baseline, as for the drawn letters.
        runs.push([start - PAD, y - base + 7, x - start]);
        start = -1;
      }
    }
  }
  const bitmap = { runs, width: advance };
  words.set(key, bitmap);
  return bitmap;
}

/** A line of shaped words, or of letters in a script without spaces, each on whole pixels. */
function cutLine(text: string, cut: Cut, font: string, rtl: boolean): Bitmap {
  const joined = cut.rise !== undefined;
  const parts = joined ? text.split(" ") : text.match(/[\p{sc=Latin}\d]+|./gu)!;
  const gap = joined ? Math.round(cut.em * 0.28) : 0;
  const runs: Run[] = [];
  let at = 0;
  for (const part of rtl ? parts.reverse() : parts) {
    const word = cutWord(part, cut, font, rtl);
    runs.push(...word.runs.map(([x, y, length]): Run => [at + x, y, length]));
    at += word.width + gap;
  }
  return { runs, width: at - gap };
}

/** Where a line can break: between words, and in Chinese and Japanese also between letters. */
function piecesOf(text: string): string[] {
  if (!CJK.test(text)) return text.split(/(?<= )/);
  return Array.from(new Intl.Segmenter("zh", { granularity: "word" }).segment(text), ({ segment }) => segment).reduce<
    string[]
  >((pieces, piece) => {
    // A closing mark does not start a line.
    if (pieces.length > 0 && /^[\p{P}\s]/u.test(piece)) pieces[pieces.length - 1] += piece;
    else pieces.push(piece);
    return pieces;
  }, []);
}

/**
 * "wide" is one line with its letters far apart; "button" is one line in a box that fits it;
 * "item" has the bullet of a list beside it, outside the SVG.
 */
export type Look = "title" | "text" | "item" | "wide" | "button";

/** How far the bullet of a list is from its text, in CSS pixels. */
const BULLET_GAP = 14;

/** The most pixels from one letter to the next in a wide line. */
const ACROSS = 14;

/** `size` CSS pixels as a whole number of the screen's own pixels. */
export function wholePixels(size: number): number {
  const ratio = window.devicePixelRatio || 1;
  return Math.max(1, Math.round(size * ratio)) / ratio;
}

/** Fill an SVG that holds one path with the text, in lines as wide as the element round it. */
function layPixels(svg: SVGSVGElement, text: string, look: Look): void {
  const width = look === "button" ? Infinity : (svg.parentElement?.clientWidth ?? 0);
  // Zero for a text that is not on the page now, such as the offline step of the sign-in window.
  if (!width) return;
  const { direction, fontFamily } = getComputedStyle(svg);
  const rtl = direction === "rtl";
  const cut = cutOf(text);
  // Shaped letters have twice the detail, so one of their pixels is smaller. A coarse screen
  // rounds down: at the next size they would shout. In a low window the game needs the room.
  const small = cut ? (window.devicePixelRatio > 1 && window.innerHeight >= 660 ? 1.5 : 1) : 2;
  const pixel = wholePixels(look === "title" ? (cut ? 2 : 3) : small);
  const cols = Math.floor(width / pixel);
  const spread = look === "wide";
  const pitch = Math.max(WIDEST + 1, Math.min(ACROSS, Math.floor(cols / lettersOf(text).length)));
  const lineOf = (line: string) => {
    if (cut) return cutLine(line, cut, fontFamily, rtl);
    return spread ? drawnLine(line.toLocaleUpperCase(document.documentElement.lang || undefined), pitch) : drawnLine(line);
  };
  const lines: string[] = [];
  for (const piece of spread ? [text] : piecesOf(text)) {
    const longer = (lines.at(-1) ?? "") + piece;
    if (lines.length > 0 && lineOf(longer.trimEnd()).width <= cols) lines[lines.length - 1] = longer;
    else lines.push(piece);
  }
  const bitmaps = lines.map((line) => lineOf(line.trim()));
  const across = Math.max(...bitmaps.map((line) => line.width));
  const height = cut?.line ?? 14;
  const top = cut ? Math.round(cut.em * 1.05) - 7 : 3;
  const path = bitmaps.flatMap((line, i) =>
    line.runs.map(([x, y, length]) => {
      const left = x + (rtl ? across - line.width : 0);
      return `M${left} ${top + y + i * height}h${length}v1h-${length}z`;
    }),
  );
  if (look === "item") {
    // At half the height of the small letters, or of a shaped line.
    const [dot, middle] = cut ? [3, 0] : [2, 3];
    const gap = Math.round(BULLET_GAP / pixel);
    path.push(`M${rtl ? across + gap - dot : -gap} ${top + middle}h${dot}v${dot}h-${dot}z`);
  }
  const down = height * bitmaps.length;
  svg.setAttribute("viewBox", `0 0 ${across} ${down}`);
  svg.setAttribute("width", String(across * pixel));
  svg.setAttribute("height", String(down * pixel));
  svg.firstElementChild?.setAttribute("d", path.join(""));
}

/** Load the faces that a text of shaped letters is cut from, while there is a network. */
export async function loadLetters(text: string, font: string): Promise<void> {
  const cut = cutOf(text);
  // Without the face the letters come from a font of the system.
  if (cut) await document.fonts.load(`${cut.weight} ${cut.em}px ${font}`, text).catch(() => []);
}

/** Keep the text in an SVG in step with the width round it. Returns the way to stop. */
export function showPixels(svg: SVGSVGElement, text: string, look: Look): () => void {
  let stopped = false;
  const lay = () => layPixels(svg, text, look);
  const watch = new ResizeObserver(lay);
  const start = () => {
    if (stopped) return;
    lay();
    if (svg.parentElement) watch.observe(svg.parentElement);
    // A move to another screen changes the size of a pixel, not the width.
    window.addEventListener("resize", lay);
  };
  if (cutOf(text)) void loadLetters(text, getComputedStyle(svg).fontFamily).then(start);
  else start();
  return () => {
    stopped = true;
    watch.disconnect();
    window.removeEventListener("resize", lay);
  };
}

const ICON = 17;
const TURNS = 8;
const TURN_HOLD_MS = 875;

/** The restart button: a square with an arrow that goes round, `turn` eighths of the way. */
function restartIcon(turn: number): string {
  const middle = ICON / 2;
  const angle = (turn / TURNS) * 2 * Math.PI;
  let path = "";
  for (let y = 0; y < ICON; y++) {
    for (let x = 0; x < ICON; x++) {
      const corner = (x === 0 || x === ICON - 1) && (y === 0 || y === ICON - 1);
      // The place of the pixel on the arrow at rest.
      const [dx, dy] = [x + 0.5 - middle, y + 0.5 - middle];
      const u = dx * Math.cos(angle) + dy * Math.sin(angle);
      const v = dy * Math.cos(angle) - dx * Math.sin(angle);
      const far = Math.hypot(u, v);
      const round = far > 3.2 && far < 5.2 && !(u > 0 && v < 0);
      const head = u >= -0.6 && u < 3.1 && Math.abs(v + 4.2) < 3.1 - u;
      if (!corner && !round && !head) path += `M${x} ${y}h1v1h-1z`;
    }
  }
  return path;
}

/** Draw the restart icon in an SVG with one path: it waits, goes round once, and rests. */
export function spinRestart(svg: SVGSVGElement): () => void {
  const draw = (turn: number) => svg.firstElementChild?.setAttribute("d", restartIcon(turn));
  const size = wholePixels(2);
  svg.setAttribute("viewBox", `0 0 ${ICON} ${ICON}`);
  svg.setAttribute("width", String(ICON * size));
  svg.setAttribute("height", String(ICON * size));
  draw(0);
  const timers = Array.from({ length: TURNS }, (_, i) =>
    setTimeout(() => draw((i + 1) % TURNS), TURN_HOLD_MS + (i * TURN_HOLD_MS) / TURNS),
  );
  return () => timers.forEach(clearTimeout);
}

/** The step from one letter of a score to the next, in pixels. */
export const FIGURE = 6;

/** Draw a score on a canvas, in device pixels, in figures of one width. */
export function drawPixels(
  ctx: CanvasRenderingContext2D,
  text: string,
  left: number,
  top: number,
  size: number,
): void {
  Array.from(text).forEach((letter, i) => {
    for (const [x, y, length] of glyphOf(letter, true)?.runs ?? []) {
      ctx.fillRect(left + (i * FIGURE + x) * size, top + y * size, length * size, size);
    }
  });
}
