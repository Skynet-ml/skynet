/**
 * How an approval card writes a value: exactly as the tool gets it. The rows of
 * a finished call read easier (``entry-format.ts``), but a person who says yes
 * to a call must see all of it.
 */

/** A number that JavaScript cannot hold or would write in another way, as the text that is sent. */
export class ExactNumber {
  readonly text: string;
  constructor(text: string) {
    this.text = text;
  }
}

// The same characters as `_unseen` in the backend's chat_repo_publish.py: a reader cannot see them, or they
// reorder the text around them. The last five are drawn as empty space but are in no such Unicode class.
const UNSEEN =
  /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}\p{Default_Ignorable_Code_Point}\u2800\u{13441}\u{13442}\u{16fe4}\u{1d159}]/gu;

// The backslashes before a hidden character or before text that reads as the code of one.
const CODE_BACKSLASHES = new RegExp(
  `\\\\+(?=u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|(?![ \\n\\t])${UNSEEN.source})`,
  "gu",
);

/**
 * Write each character that a reader cannot see as its code; spaces, tabs and line ends stay.
 * A backslash that could start such a code is doubled, so the text of a code never looks like the character.
 */
export function visibleText(text: string): string {
  return text.replace(CODE_BACKSLASHES, "$&$&").replace(UNSEEN, (char) => {
    if (char === " " || char === "\n" || char === "\t") return char;
    const code = char.codePointAt(0) ?? 0;
    return code < 0x10000
      ? `\\u${code.toString(16).padStart(4, "0")}`
      : `\\U${code.toString(16).padStart(8, "0")}`;
  });
}

// Text that reads as a number, a word of JSON, an empty list or object, or text in quotes.
const READS_AS_OTHER = /^(?:true|false|null|-?\d[\d.eE+-]*|\[\]|\{\}|".*")$/s;

/** Write a text in full, in quotes when it is empty, has blank ends or reads as another kind of value. */
export function exactText(text: string): string {
  const shown = visibleText(text);
  return !text || text !== text.trim() || READS_AS_OTHER.test(text) ? `"${shown}"` : shown;
}

/** Write a value that has no parts of its own. */
export function exactLeaf(value: unknown): string {
  if (typeof value === "string") return exactText(value);
  if (value instanceof ExactNumber) return value.text;
  return JSON.stringify(value) ?? String(value);
}

/** The parts of a list or an object, or null for a value that has none. */
export function exactParts(value: unknown): Array<[string, unknown]> | null {
  if (!value || typeof value !== "object" || value instanceof ExactNumber) return null;
  const parts = Array.isArray(value)
    ? value.map((item, i) => [String(i + 1), item] as [string, unknown])
    : Object.entries(value);
  return parts.length ? parts : null;
}

/**
 * Put the exact text of a number back at its place.
 *
 * Args:
 *   value: A call's arguments, or a part of them.
 *   numbers: The texts, by the JSON pointer of the number.
 *   path: The JSON pointer of the value.
 *
 * Returns:
 *   The value with an ExactNumber for each text.
 */
export function withExactNumbers(
  value: unknown,
  numbers: Record<string, string>,
  path = "",
): unknown {
  if (typeof value === "number")
    return Object.hasOwn(numbers, path) ? new ExactNumber(numbers[path]!) : value;
  if (Array.isArray(value))
    return value.map((item, i) => withExactNumbers(item, numbers, `${path}/${i}`));
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [
      key,
      withExactNumbers(item, numbers, `${path}/${key.replaceAll("~", "~0").replaceAll("/", "~1")}`),
    ]),
  );
}

/** The rows of an approval card: every argument of the call. */
export function approvalEntries(payload: {
  arguments: Record<string, unknown>;
  exact_numbers?: Record<string, string>;
}): Array<[string, unknown]> {
  const { arguments: args, exact_numbers: numbers } = payload;
  return Object.entries((numbers ? withExactNumbers(args, numbers) : args) ?? {});
}
