/** Finds words in what the user and the agent wrote, and not in the text that Skynet adds to a user's message. */
import { graphemeBounds, messageMatcher, plainSearchText, withoutWebhookUrlToken } from "./t3.ts";

// The same rules as `own_text` in the backend's `turn_context.py` and `ownText` in the frontend's `turn-stream.ts`.
const CONTEXT = '\n\n<skynet_context id="';
const CONTEXT_END = "\n</skynet_context>";
const GUEST = /^Message from guest [^\n]+, sent by the owner:\n\n/;
const COPIED_GUEST = /^ (?=Message from guest [^\n]+, sent by the owner:\n\n)/;
/** `first_message` in the backend's `history.py` writes this in front of the first new message of an old chat. */
const EARLIER =
  /^<earlier_conversation>\nThis chat started before this session\. These are its newest messages, for context\.\n\n([\s\S]*?)\n<\/earlier_conversation>\n\n/;
const SPEAKER = /(^|\n\n)(?:User|Assistant): /g;

/** The length of T3's own previews, and how much text stands before the match. */
const SNIPPET_LENGTH = 240;
const SNIPPET_LEAD = 24;

/** A user's message without the text of Skynet. The copied messages of an old chat stay: a search must find them. */
function searchableText(text: string): string {
  const typed = text.endsWith(CONTEXT_END) && text.includes(CONTEXT) && !GUEST.test(text) ? text.slice(0, text.lastIndexOf(CONTEXT)) : text;
  return typed.replace(EARLIER, (_all, earlier: string) => `${earlier.replace(SPEAKER, "$1")}\n\n`).replace(COPIED_GUEST, "");
}

export const hasSkynetText = (text: string): boolean => searchableText(text) !== text;

/** The text around a match, in the form of T3's previews (`buildSearchSnippet` in its `ThreadSearch.ts`). */
function snippetAt(text: string, match: number): string {
  let start = Math.max(0, match - SNIPPET_LEAD);
  if (start > 0) {
    start += text.slice(start, match).search(/\s/) + 1;
    const letter = graphemeBounds(text, start);
    if (letter.start < start) start = letter.end <= match ? letter.end : letter.start;
  }
  const shown = text.slice(start).replace(/\s+/g, " ").trim();
  const end = shown.length <= SNIPPET_LENGTH - 2 ? shown.length : graphemeBounds(shown, SNIPPET_LENGTH - 2).start;
  return `${start > 0 ? "…" : ""}${shown.slice(0, end)}${end < shown.length ? "…" : ""}`;
}

/** The preview of the best match in a chat's messages (oldest first), or null. T3's order: quality, the user's own words, the newest. */
export function searchOwnText(messages: readonly { readonly role: string; readonly text: string }[], query: string): string | null {
  const match = messageMatcher(query);
  let best: { text: string; quality: number; offset: number; user: boolean } | null = null;
  for (const message of messages) {
    const user = message.role === "user";
    if (!user && message.role !== "assistant") continue;
    const text = withoutWebhookUrlToken(plainSearchText(user ? searchableText(message.text) : message.text));
    const found = match(text);
    if (found && (!best || found.quality > best.quality || (found.quality === best.quality && (user || !best.user)))) best = { ...found, text, user };
  }
  return best && snippetAt(best.text, best.offset);
}
