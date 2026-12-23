/**
 * Two marks stand around the text that a model wrote inside a user's message. They show nothing. The
 * server takes them off, and keeps that text from loading a file, a skill or a plugin
 * (`_model_parts` in cli_turn.py). A mark with no partner covers its line up to the next mark.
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

// A name that can load a file, a skill or a plugin.
const NAME = /(?:\[@|[$@])[^\s$@[]*/g;

/**
 * Mark a message again after the user edited it. A name stays the model's when the model's text holds it,
 * also with more text typed after it. Any other name is the user's own, so it works.
 *
 * Args:
 *   original: The message before the edit, with its marks.
 *   draft: The edited text.
 */
export function keepModelMarks(original: string, draft: string): string {
  const written = [...original.matchAll(/\u2063([^\u2063\u2064\n]*)/g)].map((part) => part[1]!).join("\n");
  if (!written) return draft;
  const text = withoutMarks(draft);
  if (text === withoutMarks(original)) return original;
  const names = (written.match(NAME) ?? [])
    .map((name) => name.replace(/[^\p{L}\p{N}]+$/u, ""))
    .filter(Boolean);
  return text.replace(NAME, (name) =>
    written.includes(name) || names.some((known) => name.startsWith(known)) ? modelText(name) : name,
  );
}
