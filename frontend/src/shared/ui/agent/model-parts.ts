/**
 * The places in a text that the user did not write, such as a question or an option of the agent.
 *
 * Every text on its way to the agent has this record next to it: a draft, a message of the history, a
 * queued message and a sent one. The text itself holds no marks. `movedParts`, `restoredParts` and
 * `carriedParts` are the only rules that move the places, and `typedNames` is the only rule that tells
 * whether a command, a skill or a mention is the user's own.
 */

/** Each `[start, end]` of the text that the user did not write, in order. */
export type ModelParts = ReadonlyArray<readonly [number, number]>;

/** A text with the places in it that the user did not write. */
export interface Written {
  text: string;
  modelParts: ModelParts;
}

/** A message on its way to the agent. A plain string holds only text of the user or of the app. */
export type Message = string | Written;

export const NO_PARTS: ModelParts = [];

export const asWritten = (message: Message): Written =>
  typeof message === "string" ? { text: message, modelParts: NO_PARTS } : message;

/** The reverse of `asWritten`: a text with no parts is a plain string again. */
export const asMessage = ({ text, modelParts }: Written): Message =>
  modelParts.length ? { text, modelParts } : text;

export const sameParts = (a: ModelParts, b: ModelParts) => a === b || String(a) === String(b);

/** The parts in order and inside a text of `length`. Parts that touch become one. */
function cleanParts(parts: ModelParts, length: number): ModelParts {
  const out: Array<[number, number]> = [];
  for (const [from, to] of [...parts].sort((a, b) => a[0] - b[0])) {
    const start = Math.max(0, from);
    const end = Math.min(to, length);
    if (start >= end) continue;
    const last = out.at(-1);
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else out.push([start, end]);
  }
  return out;
}

// The blocks of a message that show as cards (pasted-text.ts, line-comments.ts).
const CARD_TAG = /<(?=\/?(?:pasted_text|attached_file|line_comment)\b)/g;

/**
 * Text that the user did not write. The server's own marks (model_text.py) cannot come in with it, and it
 * cannot make a card: a card counts as the user's.
 */
export function byModel(text: string): Written {
  const clean = text.replace(/[\u2063\u2064]/g, "").replace(CARD_TAG, "< ");
  return { text: clean, modelParts: clean ? [[0, clean.length]] : NO_PARTS };
}

/** Join texts in order. A plain string is text of the user or of the app. */
export function joinWritten(pieces: readonly Message[], separator = ""): Written {
  let text = "";
  const parts: Array<readonly [number, number]> = [];
  pieces.forEach((piece, i) => {
    if (i) text += separator;
    if (typeof piece !== "string")
      parts.push(
        ...piece.modelParts.map(
          ([start, end]) => [start + text.length, end + text.length] as const,
        ),
      );
    text += typeof piece === "string" ? piece : piece.text;
  });
  return { text, modelParts: cleanParts(parts, text.length) };
}

/** An app text with text of a model in its placeholders. `fill` writes the app text around the values. */
export function fillWritten<K extends string>(
  values: Record<K, string>,
  fill: (values: Record<K, string>) => string,
): Written {
  const keys = Object.keys(values) as K[];
  const standIns = Object.fromEntries(keys.map((key, i) => [key, `\ufdd0${i}\ufdd1`])) as Record<
    K,
    string
  >;
  return joinWritten(
    fill(standIns)
      .split(/\ufdd0(\d+)\ufdd1/)
      .map((piece, i) => (i % 2 ? byModel(values[keys[Number(piece)]!]) : piece)),
  );
}

/** `count` mark characters that the texts do not hold, or null when they hold almost all of them. */
export function freeMarks(count: number, ...texts: string[]): string[] | null {
  const used = new Set(texts.flatMap((text) => text.match(/[\ufdd0-\ufdef]/g) ?? []));
  const free: string[] = [];
  for (let code = 0xfdd0; code <= 0xfdef && free.length < count; code++) {
    const mark = String.fromCharCode(code);
    if (!used.has(mark)) free.push(mark);
  }
  return free.length === count ? free : null;
}

/** The parts that a stored value holds for a text. A value in another form has none. */
export function partsIn(text: string, stored: unknown): ModelParts {
  if (!Array.isArray(stored)) return NO_PARTS;
  const places = stored.filter(
    (part): part is [number, number] =>
      Array.isArray(part) && part.length === 2 && part.every((at) => Number.isInteger(at)),
  );
  return cleanParts(places, text.length);
}

const firstChar = (text: string) => String.fromCodePoint(text.codePointAt(0)!).length;
const lastChar = (text: string) => [...text.slice(-2)].at(-1)!.length;

/**
 * The parts of a text after `change` cuts, joins or trims it, with their places in the result.
 *
 * It is the rule of `moveTags`: `change` runs on the text with marks in it, so it must only move text
 * and not look at the length. The marks stand inside each word, where a trim cannot take them. When
 * they change the result, all of it counts as text that the user did not write.
 */
export function movedParts(
  text: string,
  parts: ModelParts | undefined,
  change: (text: string) => string,
): ModelParts {
  const places = cleanParts(parts ?? NO_PARTS, text.length);
  if (!places.length) return NO_PARTS;
  const result = change(text);
  const all: ModelParts = result ? [[0, result.length]] : NO_PARTS;
  const marks = freeMarks(3, text, result);
  if (!marks) return all;
  const [first, last, only] = marks as [string, string, string];
  let source = "";
  let from = 0;
  for (const [start, end] of places) {
    source += text.slice(from, start);
    source += text.slice(start, end).replace(/\S+/g, (word) => {
      const head = firstChar(word);
      if (head === word.length) return word + only;
      const tail = word.length - lastChar(word);
      return `${word.slice(0, head)}${first}${word.slice(head, tail)}${last}${word.slice(tail)}`;
    });
    from = end;
  }
  const moved = change(source + text.slice(from));
  let clean = "";
  let open = -1;
  let whole = true;
  const words: Array<[number, number]> = [];
  for (const piece of moved.split(new RegExp(`([${first}${last}${only}])`))) {
    if (piece === first) {
      whole &&= open < 0 && clean !== "";
      open = clean ? clean.length - lastChar(clean) : 0;
    } else if (piece === only) {
      whole &&= open < 0 && clean !== "";
      if (clean) words.push([clean.length - lastChar(clean), clean.length]);
    } else if (piece === last) {
      whole &&= open >= 0;
      words.push([open, -1]);
      open = -1;
    } else {
      if (piece && words.at(-1)?.[1] === -1) words.at(-1)![1] = clean.length + firstChar(piece);
      clean += piece;
    }
  }
  if (!whole || open >= 0 || words.at(-1)?.[1] === -1 || clean !== result) return all;
  // Only space between two words: they are one part again.
  const joined: Array<[number, number]> = [];
  for (const [start, end] of words) {
    const before = joined.at(-1);
    if (before && !result.slice(before[1], start).trim()) before[1] = end;
    else joined.push([start, end]);
  }
  return joined;
}

/** A message after `change`, with its parts. */
export function changed(message: Message, change: (text: string) => string): Message {
  const { text, modelParts } = asWritten(message);
  return asMessage({ text: change(text), modelParts: movedParts(text, modelParts, change) });
}

/** The reverse of `movedParts` for a `change` that cuts one text out: the places in `text` itself. */
export function restoredParts(
  text: string,
  parts: ModelParts | undefined,
  change: (text: string) => string,
): ModelParts {
  if (!parts?.length) return NO_PARTS;
  const cut = change(text);
  for (let at = cut ? text.indexOf(cut) : -1; at >= 0; at = text.indexOf(cut, at + 1)) {
    const back = movedParts(text, [[at, at + cut.length]], change);
    if (back.length === 1 && !cut.slice(0, back[0]![0]).trim() && !cut.slice(back[0]![1]).trim())
      return cleanParts(
        parts.map(([start, end]) => [start + at, end + at]),
        text.length,
      );
  }
  return carriedParts({ text: cut, modelParts: parts }, text);
}

/** The words of a text without the signs around them, as a name stands in it. */
const wordsIn = (text: string) => [...text.matchAll(/[$@/\p{L}\p{N}](?:\S*[\p{L}\p{N}])?/gu)];

/**
 * The parts of a text that a program put in the place of `old`, when only the two texts are known.
 * The start and the end that did not change keep their parts. Text with an unsure origin counts as text
 * that the user did not write: a piece that can be of the start or of the end, a change in a part that
 * stays, and a word that the change took away from a part and that is in the new text again.
 */
export function carriedParts(old: Written, next: string): ModelParts {
  if (!old.modelParts.length) return NO_PARTS;
  const a = old.text.trim();
  const b = next.trim();
  const inA = old.text.indexOf(a);
  const inB = next.indexOf(b);
  const most = Math.min(a.length, b.length);
  let head = 0;
  while (head < most && a[head] === b[head]) head++;
  let tail = 0;
  while (tail < most && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  const by = inB + b.length - (inA + a.length);
  // What changed: `from` to `cut` of the old text became `from + inB - inA` to `put` of the new one.
  const from = inA + head;
  const cut = Math.max(from, inA + a.length - tail);
  const start = inB + head;
  const put = Math.max(start, inB + b.length - tail);
  const touched = old.modelParts.filter(([first, last]) => first < cut && last > from);
  const added: ModelParts = touched.some(([first, last]) => first < from || last > cut)
    ? [[start, put]]
    : [];
  const gone = new Set(
    touched.flatMap(([first, last]) =>
      wordsIn(old.text.slice(Math.max(first, from), Math.min(last, cut))).map(([word]) => word),
    ),
  );
  const back = wordsIn(next.slice(start, put))
    .filter(([word]) => gone.has(word))
    .map((m) => [start + m.index, start + m.index + m[0].length] as const);
  const kept = old.modelParts.flatMap(([first, last]): Array<readonly [number, number]> => {
    const before = [first, Math.min(last, inA + head)] as const;
    const after = [Math.max(first, inA + a.length - tail), last] as const;
    return [
      ...(before[0] < before[1] ? [[before[0] - inA + inB, before[1] - inA + inB] as const] : []),
      ...(after[0] < after[1] ? [[after[0] + by, after[1] + by] as const] : []),
    ];
  });
  return cleanParts([...kept, ...added, ...back], next.length);
}

/**
 * The parts of a draft that a program changed to `next`: what stays of the old draft keeps its parts, and
 * text that comes in keeps its own.
 */
export function updatedParts(old: Written, next: Message): ModelParts {
  const { text, modelParts } = asWritten(next);
  return cleanParts([...carriedParts(old, text), ...modelParts], text.length);
}

/** A name in a text that makes something happen. */
export interface TypedName {
  kind: "command" | "skill" | "mention";
  start: number;
  end: number;
}

// The skill pattern is the backend's (skills.py `_MENTION_RE`).
const NAMES = [
  ["command", /(?<=^\s*)\/[^\s/]+(?=\s|$)/g],
  ["skill", /(?<![\w$])\$[A-Za-z0-9_][A-Za-z0-9_:.-]*/g],
  ["mention", /(?<=^|\s)@[^\s@]+/g],
] as const;

const overlaps = (parts: ModelParts, start: number, end: number) =>
  parts.some(([from, to]) => from < end && to > start);

const namesIn = (text: string): TypedName[] =>
  NAMES.flatMap(([kind, pattern]) =>
    [...text.matchAll(pattern)].map((m) => ({ kind, start: m.index, end: m.index + m[0].length })),
  );

/**
 * The commands, skills and mentions that the user wrote. This is the one decision for each path: the
 * composer's commands and its paint, a send, an edit and a late pick.
 *
 * A name with one character that the user did not write is not the user's, also when the user typed the
 * rest of it. So an edit inside a model's name never makes it work, and a name that the user types next
 * to it does.
 */
export const typedNames = ({ text, modelParts }: Written): TypedName[] =>
  namesIn(text).filter(({ start, end }) => !overlaps(modelParts, start, end));

/** The command at the start of a text, when the user wrote it. */
export const typedCommand = (written: Written): TypedName | null =>
  typedNames(written).find(({ kind }) => kind === "command") ?? null;

/** The parts of `name` that are in none of the `own` names. */
const without = (name: TypedName, own: readonly TypedName[]): ModelParts =>
  own.reduce<ModelParts>(
    (parts, { start, end }) =>
      parts
        .flatMap(([from, to]) => [
          [from, Math.min(to, start)] as const,
          [Math.max(from, end), to] as const,
        ])
        .filter(([from, to]) => from < to),
    [[name.start, name.end]],
  );

/**
 * The parts as the server gets them, in code points. A name that is only partly the model's goes out
 * whole as the model's, but for a name inside it that `typedNames` gives to the user.
 */
export function partsToWire({ text, modelParts }: Written): ModelParts | undefined {
  if (!modelParts.length) return undefined;
  const mixed = namesIn(text).filter(({ start, end }) => overlaps(modelParts, start, end));
  const own = typedNames({ text, modelParts });
  const parts = cleanParts(
    [...modelParts, ...mixed.flatMap((name) => without(name, own))],
    text.length,
  );
  const points = (at: number) => [...text.slice(0, at)].length;
  return parts.length ? parts.map(([start, end]) => [points(start), points(end)]) : undefined;
}

/** The parts that the server sent for a text, in the offsets that the app uses. */
export function partsFromWire(text: string, parts: ModelParts | undefined): ModelParts {
  if (!parts?.length) return NO_PARTS;
  const chars = [...text];
  const offset = (at: number) => chars.slice(0, at).join("").length;
  return cleanParts(
    parts.map(([start, end]) => [offset(start), offset(end)]),
    text.length,
  );
}
