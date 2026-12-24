// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { NO_PARTS, sameParts, type ModelParts } from "./model-parts.ts";
import type { AgentMessage, ModelTag } from "./types";

/**
 * Shell-style recall of the user's sent messages in the composer. `index`
 * is the shown entry's position from the oldest, so a message that arrives
 * while the user browses does not shift it; null means the user is on their
 * own draft, which `draft` keeps while they browse.
 */
export interface HistoryNav {
  index: number | null;
  draft: HistoryEntry;
}

/** A text with its own records: two messages with one text can differ in their tags and parts. */
export interface HistoryEntry {
  text: string;
  tags: readonly ModelTag[];
  /** The places in the text that the user did not write. */
  parts: ModelParts;
}

export const HISTORY_IDLE: HistoryNav = {
  index: null,
  draft: { text: "", tags: [], parts: NO_PARTS },
};

/** The user's visible sent messages, oldest first, without repeats in a row. A schedule's turn is not one. */
export function sentHistory(messages: readonly AgentMessage[] | undefined): HistoryEntry[] {
  const out: HistoryEntry[] = [];
  for (const m of messages ?? []) {
    if (m.role !== "user" || m.hidden || m.scheduled || !m.content.trim()) continue;
    const entry = { text: m.content, tags: m.modelTags ?? [], parts: m.modelParts ?? NO_PARTS };
    if (JSON.stringify(out.at(-1)) !== JSON.stringify(entry)) out.push(entry);
  }
  return out;
}

/**
 * Which way an arrow key browses the history, or null to leave the key to the
 * textarea. Up works only with the caret on the first line and Down only on
 * the last line, so moving through a multi-line draft keeps working.
 */
export function historyKeyDirection(
  key: { key: string; shiftKey: boolean; altKey: boolean; ctrlKey: boolean; metaKey: boolean },
  field: { value: string; selectionStart: number; selectionEnd: number },
): "older" | "newer" | null {
  if (key.altKey || key.ctrlKey || key.metaKey || key.shiftKey) return null;
  if (field.selectionStart !== field.selectionEnd) return null;
  const caret = field.selectionStart;
  if (key.key === "ArrowUp" && !field.value.slice(0, caret).includes("\n")) return "older";
  if (key.key === "ArrowDown" && !field.value.slice(caret).includes("\n")) return "newer";
  return null;
}

/** Whether the draft still is an entry: the same text with the same tags and parts at the same places. */
const sameEntry = (a: HistoryEntry, b: HistoryEntry) => {
  const tagsOf = ({ tags }: HistoryEntry) =>
    JSON.stringify(tags.map(({ value, effort, at }) => [value, effort ?? null, at ?? []]));
  return a.text === b.text && tagsOf(a) === tagsOf(b) && sameParts(a.parts, b.parts);
};

/**
 * Step through the history. Returns the new state and the entry to show, or
 * null when there is nowhere to go. A draft that no longer matches the shown
 * entry (the user edited its text or its tags, sent it, or the chat changed) becomes the new
 * draft, so browsing never loses typed text.
 */
export function stepHistory(
  entries: readonly HistoryEntry[],
  nav: HistoryNav,
  now: HistoryEntry,
  direction: "older" | "newer",
): { nav: HistoryNav; entry: HistoryEntry } | null {
  const shown = nav.index === null ? undefined : entries[nav.index];
  const current: HistoryNav = shown && sameEntry(shown, now) ? nav : { index: null, draft: now };
  if (direction === "older") {
    const index = current.index === null ? entries.length - 1 : current.index - 1;
    if (index < 0) return null;
    return { nav: { index, draft: current.draft }, entry: entries[index]! };
  }
  if (current.index === null) return null;
  const index = current.index + 1;
  if (index >= entries.length) return { nav: HISTORY_IDLE, entry: current.draft };
  return { nav: { index, draft: current.draft }, entry: entries[index]! };
}
