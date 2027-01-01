/**
 * Cleans the text around a search match. Skynet puts an old chat's messages in front of its first new one (`ownText`),
 * between two tags and with one line for the CLI. The user never wrote those, so no result may show or match them.
 */
const OPEN = "<earlier_conversation> This chat started before this session. These are its newest messages, for context.";
const CLOSE = "</earlier_conversation>";
/** What Skynet tells the agent stands behind the user's words (`withoutContext`). */
const NOTES = /<skynet_context id=.*$/;
const NOTES_END = /^.*<\/skynet_context>/;
/** Shorter pieces of a cut tag are normal text more often. */
const MIN_PIECE = 6;

/** Removes `mark`, also when the snippet starts or ends in the middle of it. */
function without(text: string, mark: string): string {
  const parts = text.split(mark);
  if (parts.length > 1) return parts.map((part) => part.trim()).filter(Boolean).join(" ");
  for (let size = mark.length - 1; size >= MIN_PIECE; size -= 1) {
    if (text.startsWith(mark.slice(-size))) return text.slice(size).trim();
    if (text.endsWith(mark.slice(0, size))) return text.slice(0, -size).trim();
  }
  return text;
}

/** The snippet as the user wrote it, or null when only Skynet's own words matched. */
export function ownSnippet(snippet: string, query: string): string | null {
  const text = snippet.replace(/\s+/g, " ").trim();
  const from = text.startsWith("…") ? 1 : 0;
  const to = text.endsWith("…") ? text.length - 1 : text.length;
  const inner = text.slice(from, to).trim();
  const own = without(without(inner.replace(NOTES, "").replace(NOTES_END, "").trim(), OPEN), CLOSE);
  if (own === inner) return snippet;
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.some((word) => own.toLowerCase().includes(word))) return null;
  return `${from ? "…" : ""}${own}${to < text.length ? "…" : ""}`;
}
