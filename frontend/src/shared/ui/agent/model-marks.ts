/**
 * Two marks stand around the text that a model wrote inside a message while the app writes it. A message in
 * the chat is clean: its `modelParts` say which text the user did not write, and the server keeps that text
 * from starting a command or loading a file, a skill or a plugin (model_text.py). A mark with no partner
 * covers its line up to the next mark.
 */
const OPEN = "\u2063";
const CLOSE = "\u2064";

/** The text with no marks, as the user sees it. */
export function withoutMarks(text: string): string {
  return text.replace(/[\u2063\u2064]/g, "");
}

/** Text that a model wrote, for a user's message. Each line has its own marks. */
export function modelText(text: string): string {
  return withoutMarks(text).replace(/[^\n]+/g, `${OPEN}$&${CLOSE}`);
}

/** The places in a message that the user did not write: each `[start, end]`, in code points. */
export type ModelParts = ReadonlyArray<readonly [number, number]>;

/** A written message as the chat keeps it: its clean text, and the parts that a model wrote. */
export function splitMarks(marked: string): { content: string; modelParts?: ModelParts } {
  // The texts are at the even places, and the mark or line break between them at the odd ones.
  const pieces = ["\n", ...marked.split(/([\u2063\u2064\n])/), "\n"];
  const parts: Array<[number, number]> = [];
  let at = 0;
  // Only line breaks since the last part: the next part joins it, as the marks go around each line.
  let joins = false;
  for (let i = 1; i < pieces.length - 1; i += 2) {
    const size = [...pieces[i]!].length;
    if (size && (pieces[i - 1] === OPEN || pieces[i + 1] === CLOSE)) {
      const last = parts.at(-1);
      if (joins && last) last[1] = at + size;
      else parts.push([at, at + size]);
      joins = true;
    } else if (size) joins = false;
    at += size + (pieces[i + 1] === "\n" ? 1 : 0);
  }
  return { content: withoutMarks(marked), ...(parts.length ? { modelParts: parts } : {}) };
}

/** A message of the chat with its marks back, to write another message from it. */
export function withMarks(message: { content: string; modelParts?: ModelParts }): string {
  if (!message.modelParts?.length) return message.content;
  const chars = [...message.content];
  let done = 0;
  const marked = message.modelParts.map(([start, end]) => {
    const from = Math.max(start, done);
    const text = chars.slice(done, from).join("") + modelText(chars.slice(from, end).join(""));
    done = Math.max(from, end);
    return text;
  });
  return marked.join("") + chars.slice(done).join("");
}

// A name that can load a file, a skill or a plugin, or a command at the start of a line.
const NAME = /(?:\[@|[$@]|^\/)[^\s$@[]*/gm;

/**
 * Mark a message again after the user edited it. A name stays the model's when the model's text holds it,
 * also with more text typed after it. Any other name is the user's own, so it works.
 *
 * Args:
 *   original: The message before the edit, with its marks.
 *   draft: The edited text. Marks that it already has stay, such as those of a late question in front of it.
 */
export function keepModelMarks(original: string, draft: string): string {
  const written = [...original.matchAll(/\u2063([^\u2063\u2064\n]*)/g)].map((part) => part[1]!).join("\n");
  if (!written) return draft;
  if (withoutMarks(draft) === withoutMarks(original)) return original;
  const names = (written.match(NAME) ?? [])
    .map((name) => name.replace(/[^\p{L}\p{N}]+$/u, ""))
    .filter(Boolean);
  return draft
    .split(/(\u2063[^\u2063\u2064\n]*\u2064)/)
    .map((text, i) =>
      i % 2
        ? text
        : text.replace(NAME, (name) =>
            written.includes(name) || names.some((known) => name.startsWith(known)) ? modelText(name) : name,
          ),
    )
    .join("");
}
