/**
 * The words of a TeX formula for when the chat engine is off, and for Hebrew
 * replies: the engine says formulas, but has no Hebrew words for them. The words
 * follow the language of the reply, not of the screen, so they are not
 * catalog texts.
 */
/* eslint-disable no-restricted-syntax -- the words that the voice speaks, not interface text */
export type SpeechLanguage = "en" | "he";

/** `[English, Hebrew]`; an empty text says nothing. */
const NAMES: Record<string, readonly [string, string]> = {
  alpha: ["alpha", "אלפא"],
  beta: ["beta", "בטא"],
  gamma: ["gamma", "גמא"],
  delta: ["delta", "דלתא"],
  epsilon: ["epsilon", "אפסילון"],
  varepsilon: ["epsilon", "אפסילון"],
  zeta: ["zeta", "זטא"],
  eta: ["eta", "אטא"],
  theta: ["theta", "תטא"],
  vartheta: ["theta", "תטא"],
  iota: ["iota", "יוטא"],
  kappa: ["kappa", "קאפא"],
  lambda: ["lambda", "למדא"],
  mu: ["mu", "מיו"],
  nu: ["nu", "ניו"],
  xi: ["xi", "קסי"],
  pi: ["pi", "פאי"],
  rho: ["rho", "רו"],
  sigma: ["sigma", "סיגמא"],
  tau: ["tau", "טאו"],
  phi: ["phi", "פי"],
  varphi: ["phi", "פי"],
  chi: ["chi", "כי"],
  psi: ["psi", "פסי"],
  omega: ["omega", "אומגה"],
  "+": ["plus", "ועוד"],
  "-": ["minus", "מינוס"],
  "=": ["equals", "שווה"],
  "<": ["is less than", "קטן מ"],
  ">": ["is greater than", "גדול מ"],
  "/": ["over", "חלקי"],
  "*": ["times", "כפול"],
  "!": ["factorial", "עצרת"],
  "'": ["prime", "תג"],
  "%": ["percent", "אחוז"],
  "|": ["bar", "קו"],
  times: ["times", "כפול"],
  cdot: ["times", "כפול"],
  div: ["divided by", "חלקי"],
  pm: ["plus or minus", "פלוס מינוס"],
  mp: ["minus or plus", "מינוס פלוס"],
  le: ["is at most", "קטן או שווה ל"],
  leq: ["is at most", "קטן או שווה ל"],
  ge: ["is at least", "גדול או שווה ל"],
  geq: ["is at least", "גדול או שווה ל"],
  ne: ["is not equal to", "שונה מ"],
  neq: ["is not equal to", "שונה מ"],
  approx: ["is about", "בערך"],
  sim: ["is similar to", "דומה ל"],
  equiv: ["is equivalent to", "שקול ל"],
  propto: ["is proportional to", "יחסי ל"],
  ll: ["is much less than", "קטן בהרבה מ"],
  gg: ["is much greater than", "גדול בהרבה מ"],
  in: ["in", "שייך ל"],
  notin: ["not in", "לא שייך ל"],
  subset: ["is a subset of", "מוכל ב"],
  subseteq: ["is a subset of", "מוכל ב"],
  cup: ["union", "איחוד"],
  cap: ["intersection", "חיתוך"],
  setminus: ["minus", "פחות"],
  emptyset: ["the empty set", "הקבוצה הריקה"],
  forall: ["for all", "לכל"],
  exists: ["there exists", "קיים"],
  land: ["and", "וגם"],
  wedge: ["and", "וגם"],
  lor: ["or", "או"],
  vee: ["or", "או"],
  neg: ["not", "לא"],
  to: ["to", "אל"],
  rightarrow: ["to", "אל"],
  leftarrow: ["from", "מתוך"],
  mapsto: ["maps to", "עובר אל"],
  Rightarrow: ["implies", "גורר"],
  implies: ["implies", "גורר"],
  iff: ["if and only if", "אם ורק אם"],
  Leftrightarrow: ["if and only if", "אם ורק אם"],
  infty: ["infinity", "אינסוף"],
  partial: ["partial", "נגזרת חלקית"],
  nabla: ["nabla", "נבלה"],
  sum: ["the sum", "הסכום"],
  prod: ["the product", "המכפלה"],
  int: ["the integral", "האינטגרל"],
  lim: ["the limit", "הגבול"],
  max: ["max", "מקסימום"],
  min: ["min", "מינימום"],
  sin: ["sine", "סינוס"],
  cos: ["cosine", "קוסינוס"],
  tan: ["tangent", "טנגנס"],
  log: ["log", "לוג"],
  ln: ["natural log", "לן"],
  exp: ["exp", "אקספוננט"],
  mid: ["given", "בהינתן"],
  top: ["transpose", "משוחלף"],
  circ: ["degrees", "מעלות"],
  prime: ["prime", "תג"],
  ldots: ["and so on", "וכן הלאה"],
  dots: ["and so on", "וכן הלאה"],
  cdots: ["and so on", "וכן הלאה"],
  hat: ["hat", "כובע"],
  bar: ["bar", "קו"],
  tilde: ["tilde", "טילדה"],
  vec: ["vector", "וקטור"],
  over: ["over", "חלקי"],
  root: ["the square root of", "השורש של"],
  nthRoot: ["root of", "השורש של"],
  squared: ["squared", "בריבוע"],
  cubed: ["cubed", "בשלישית"],
  power: ["to the power of", "בחזקת"],
  sub: ["sub", "אינדקס"],
  from: ["from", "מ"],
  until: ["to", "עד"],
  as: ["as", "כאשר"],
  of: ["of", "של"],
};

/** Commands that only change the look of what follows. */
const LOOK =
  /^(?:left|right|big[lrm]?|Big[lrm]?|bigg[lrm]?|Bigg[lrm]?|displaystyle|textstyle|limits|nolimits|quad|qquad|mathbf|mathrm|mathbb|mathcal|mathit|mathsf|boldsymbol|bm|[,;:! ])$/;
const LARGE = new Set(["sum", "prod", "int", "lim"]);
const ACCENTS = new Set(["hat", "bar", "tilde", "vec"]);

const TOKENS = /\\([A-Za-z]+\*?|[\s\S])|\d+(?:[.,]\d+)*|[^\s\\]/gu;

/** Say a formula in words. */
export function mathWords(tex: string, language: SpeechLanguage): string {
  const say = (name: string) => NAMES[name]?.[language === "he" ? 1 : 0] ?? "";
  // Words in \text{…} are not letters of the formula, so they leave before the split.
  const texts: string[] = [];
  const tokens =
    tex
      .replace(/\\(?:text|textbf|textit|mathrm|operatorname)\*?\s*\{([^{}]*)\}/g, (_all, text: string) =>
        // A private character stands for the text at this index.
        String.fromCharCode(0xe100 + texts.push(text) - 1),
      )
      .replace(/\\(?:begin|end)\s*\{[^}]*\}(?:\{[^}]*\})?/g, " ")
      .match(TOKENS) ?? [];
  let at = 0;

  /** One argument: a group in braces, or the next token. */
  const argument = (): string => {
    if (tokens[at] !== "{") return at < tokens.length ? one() : "";
    at += 1;
    const inside = until("}");
    at += 1;
    return inside;
  };
  const until = (close: string): string => {
    const words: string[] = [];
    while (at < tokens.length && tokens[at] !== close) words.push(one());
    return words.filter(Boolean).join(" ");
  };
  /** The bounds of a sum, a product, an integral or a limit. */
  const large = (name: string): string => {
    let low = "";
    let high = "";
    while (tokens[at] === "_" || tokens[at] === "^" || tokens[at] === "\\limits") {
      const mark = tokens[at];
      at += 1;
      if (mark === "_") low = argument();
      else if (mark === "^") high = argument();
    }
    return [
      say(name),
      low && `${say(name === "lim" ? "as" : "from")} ${low}`,
      high && `${say("until")} ${high}`,
      say("of"),
    ]
      .filter(Boolean)
      .join(" ");
  };
  const one = (): string => {
    const token = tokens[at] ?? "";
    at += 1;
    if (token === "{") {
      const inside = until("}");
      at += 1;
      return inside;
    }
    if (token === "^") {
      const power = argument();
      if (power === "2") return say("squared");
      if (power === "3") return say("cubed");
      if (power === "T") return say("top");
      return [say("top"), say("prime"), say("circ")].includes(power)
        ? power
        : `${say("power")} ${power}`;
    }
    if (token === "_") return `${say("sub")} ${argument()}`;
    if (token === "&" || token === "}" || token === "~") return "";
    if (/^[()[\],.;:?"]$/.test(token)) return token === "," ? "," : "";
    const text = texts[token.charCodeAt(0) - 0xe100];
    if (text !== undefined) return text.trim();
    if (!token.startsWith("\\")) return say(token) || token;
    const name = token.slice(1);
    if (name === "\\") return ",";
    if (/^[dt]?frac$/.test(name)) {
      const top = argument();
      return `${top} ${say("over")} ${argument()}`;
    }
    if (name === "sqrt") {
      if (tokens[at] !== "[") return `${say("root")} ${argument()}`;
      at += 1;
      const degree = until("]");
      at += 1;
      return `${degree} ${say("nthRoot")} ${argument()}`;
    }
    if (LARGE.has(name)) return large(name);
    if (ACCENTS.has(name)) return `${argument()} ${say(name)}`;
    if (LOOK.test(name)) return "";
    // A capital Greek letter has the name of the small one.
    return say(name) || say(name.toLowerCase()) || name.replace(/\W/g, "");
  };
  const words: string[] = [];
  while (at < tokens.length) words.push(one());
  return words
    .filter(Boolean)
    .join(" ")
    .replace(/\s+/g, " ")
    .replace(/ ,/g, ",")
    .trim();
}
