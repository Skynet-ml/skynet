/**
 * Cleans the text around a search match. Skynet puts an old chat's messages in front of its first new one (`ownText`),
 * between two tags and with one line for the CLI. The user never wrote those, so no result may show or match them.
 */
const LINE = "<earlier_conversation> This chat started before this session. These are its newest messages, for context.";
/** Each mark, and the shortest end of it that a cut snippet can start with. A shorter end is normal text more often. */
const MARKS: ReadonlyArray<readonly [mark: string, leastTail: number]> = [
  [LINE, "messages, for context.".length],
  ["</earlier_conversation>", "ation>".length],
  ["<skynet_context id=", "<skynet_context id=".length],
];
/** The shortest start of a mark that a cut snippet can end with. */
const MIN_HEAD = "<ea".length;
/** What Skynet tells the agent stands behind the user's words (`withoutContext`). */
const NOTES = /<skynet_context id=.*$/;
const NOTES_END = /^.*<\/skynet_context>/;

/** Removes `mark`, also when the snippet was cut in the middle of it. */
function without(text: string, mark: string, leastTail: number, cutStart: boolean, cutEnd: boolean): string {
  const parts = text.split(mark);
  if (parts.length > 1) return parts.map((part) => part.trim()).filter(Boolean).join(" ");
  for (let size = mark.length - 1; size >= MIN_HEAD; size -= 1) {
    if (cutStart && size >= leastTail && text.startsWith(mark.slice(-size))) return text.slice(size).trim();
    if (cutEnd && text.endsWith(mark.slice(0, size))) return text.slice(0, -size).trim();
  }
  return text;
}

/** The text without accents and capital letters, because the engine's search ignores both. */
function fold(text: string): string {
  return text.replaceAll("’", "'").normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
}

/** The snippet as the user wrote it, or null when only Skynet's own words matched. */
export function ownSnippet(snippet: string, query: string): string | null {
  const text = snippet.replace(/\s+/g, " ").trim();
  const cutStart = text.startsWith("…");
  const cutEnd = text.endsWith("…");
  const inner = text.replace(/^…|…$/g, "").trim();
  let own = inner.replace(NOTES, "").replace(NOTES_END, "").trim();
  for (const [mark, leastTail] of MARKS) own = without(own, mark, leastTail, cutStart, cutEnd);
  if (own === inner) return snippet;
  const words = fold(query).replace(/["“”]/g, " ").split(/\s+/).filter(Boolean);
  if (!words.some((word) => fold(own).includes(word))) return null;
  return `${cutStart ? "…" : ""}${own}${cutEnd ? "…" : ""}`;
}
