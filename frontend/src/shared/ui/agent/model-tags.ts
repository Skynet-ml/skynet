/**
 * A tagged model in a text, as a picked skill is `$name`: `@Opus 5.5`, or with an effort
 * `@Opus 5.5 High`, where a no-break space joins the effort.
 *
 * A tag is a record, never only its text. The user makes one with a pick in the "@" menu, or by
 * typing the full name in the editor. `ModelTag.at` holds its places in the Markdown text, and the
 * editor moves them with each edit. Text with no record is plain text, from wherever it came.
 */

import { EFFORT_WORDS } from "@/shared/lib/generated/effort-words";
import { effortLabel } from "@/shared/lib/model-efforts";
import { msg } from "@/shared/lib/messages";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { HOST_CLI_PROVIDERS } from "../../lib/cli-providers.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { LAB_NAMES } from "../../lib/model-provider.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { asWritten, freeMarks, type Message } from "./model-parts.ts";
import type { SkillMention } from "./file-mentions";
import type { ModelTag } from "./types";

const NBSP = "\u00a0";
// Unicode keeps U+FDD0 to U+FDEF for a program's own use, but a pasted log can still hold them.
export const TAG_START = "\ufdd0";
export const TAG_LAST = "\ufdd1";
// Markdown marks can touch a tag: "**@Opus 5.5**" is one, and so is "(@Opus 5.5)".
const BEFORE_TAG = "^|[\\s*_~([\"']";

/** The most models one message can tag; the server refuses more. */
export const MAX_MODEL_TAGS = 8;

/** A model that the text can tag. */
export interface TaggableModel {
  value: string;
  /** The name with its source, unique in the list. */
  label: string;
  /** The name alone. */
  name?: string;
  efforts?: readonly string[];
  /** A CLI that is signed out: nothing can tag it. */
  signedOut?: boolean;
}

/** One tag in a text: `nameEnd` is the end of "@name", `end` the end of the effort. */
export interface ModelToken {
  start: number;
  nameEnd: number;
  end: number;
  tag: ModelTag;
}

const names = (model: TaggableModel) => (model.name ? [model.label, model.name] : [model.label]);
const joined = (label: string) => label.replace(/\s/g, NBSP);
const effortWord = (level: string) => joined(effortLabel(level));
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

const EFFORT_NAMES = Object.entries(EFFORT_WORDS)
  .flatMap(([level, words]) => [level, ...words].map((word) => ({ level, word: joined(word) })))
  .sort((a, b) => b.word.length - a.word.length);

/** Whether a name can end here: "@GPT-6" is no tag in "@GPT-6.1", "@GPT-6x" or "@GPT-6@site.com". */
const endsAt = (text: string, at: number) =>
  !/^(?:@|[.\-_/:+%]*[\p{L}\p{M}\p{N}])/u.test(text.slice(at));

/** Whether `word` stands at `at`. Case can change a text's length, so only the slice is folded. */
const standsAt = (text: string, at: number, word: string) =>
  same(text.slice(at, at + word.length), word) && endsAt(text, at + word.length);

/** The effort written after a name in any language, and where it ends; no level for an unknown word. */
function effortAt(text: string, at: number): { level: string | null; end: number } | null {
  if (text[at] !== NBSP) return null;
  const hit = EFFORT_NAMES.find(({ word }) => standsAt(text, at + 1, word));
  if (hit) return { level: hit.level, end: at + 1 + hit.word.length };
  const word = /^\p{L}[\p{L}\p{M}\p{N}]*/u.exec(text.slice(at + 1))?.[0];
  return word ? { level: null, end: at + 1 + word.length } : null;
}

/**
 * Whether the name that ends at `at` goes on with another source, as in "@Opus 5.5 · Claude Code"
 * when that host left the list: it is then not the Opus 5.5 of the host that is left.
 */
export function hasOtherSource(text: string, at: number, models: readonly TaggableModel[]): boolean {
  if (!text.startsWith(" · ", at)) return false;
  return [
    ...models.map(({ label }) => label.slice(label.lastIndexOf(" · ") + 3)),
    msg("agent.model_menu.group_credits"),
    ...Object.values(HOST_CLI_PROVIDERS),
    ...Object.values(LAB_NAMES),
  ].some((source) => standsAt(text, at + 3, source));
}

/** Whether a tag from `start` to `end` stands alone: not in an address, a longer name or another host's. */
export const tagStands = (text: string, start: number, end: number) =>
  new RegExp(`(?:${BEFORE_TAG})$`).test(text.slice(0, start)) &&
  endsAt(text, end) &&
  !hasOtherSource(text, end, []);

/** The one model that a written name means: its full label, else its only owner. */
function modelNamed(name: string, models: readonly TaggableModel[]): TaggableModel | undefined {
  const only = (found: TaggableModel[]) => (found.length === 1 ? found[0] : undefined);
  return (
    only(models.filter((model) => same(model.label, name))) ??
    only(models.filter((model) => names(model).some((n) => same(n, name))))
  );
}

/**
 * Find each full name in a text that the user typed, the longest name first. A name that does not
 * mean one model and one of its efforts is left out. Only the editor calls this, for typed text.
 */
export function modelTokens(text: string, models: readonly TaggableModel[]): ModelToken[] {
  const open = models.filter((model) => !model.signedOut);
  if (!open.length || !text.includes("@")) return [];
  const known = open.flatMap(names).sort((a, b) => b.length - a.length);
  const out: ModelToken[] = [];
  for (const m of text.matchAll(new RegExp(`(?<=${BEFORE_TAG})@`, "g"))) {
    const start = m.index;
    if (start < (out.at(-1)?.end ?? 0)) continue;
    const name = known.find((n) => standsAt(text, start + 1, n));
    const model = name && modelNamed(name, open);
    if (!model) continue;
    const nameEnd = start + 1 + name.length;
    const effort = effortAt(text, nameEnd);
    if (effort && !(effort.level && model.efforts?.includes(effort.level))) continue;
    if (hasOtherSource(text, nameEnd, open)) continue;
    const { value, label } = model;
    out.push({
      start,
      nameEnd,
      end: effort?.end ?? nameEnd,
      tag: effort?.level ? { value, label, effort: effort.level } : { value, label },
    });
  }
  return out;
}

/** The text that tags a model: its name when no other model has it, else its label. */
export function modelTokenText(
  model: TaggableModel,
  models: readonly TaggableModel[],
  effort?: string | null,
): string {
  const name = model.name?.toLowerCase();
  const shared = models.some(
    (other) => other.value !== model.value && names(other).some((n) => n.toLowerCase() === name),
  );
  const shown = model.name && !shared ? model.name : model.label;
  return `@${shown}${effort ? NBSP + effortWord(effort) : ""}`;
}

/** Whether a text is the whole of a tag, as `modelTokenText` writes it in any language. */
function writesTag(text: string, { value, label, effort }: ModelTag): boolean {
  const cut = label.lastIndexOf(" · ");
  const name = cut > 0 ? label.slice(0, cut) : undefined;
  const [token] = modelTokens(text, [{ value, label, name, efforts: effort ? [effort] : [] }]);
  return token?.start === 0 && token.end === text.length && token.tag.effort === effort;
}

/** The tags of a Markdown text in order, where their text still stands. */
export function placedTags(text: string, tags: readonly ModelTag[] | undefined): ModelToken[] {
  let last = 0;
  return (tags ?? [])
    .flatMap(({ at = [], ...tag }) => at.map(([start, end]) => ({ start, end, tag })))
    .sort((a, b) => a.start - b.start)
    .flatMap(({ start, end, tag }) => {
      const written = text.slice(start, end);
      if (start < last || end > text.length) return [];
      // A Markdown text can escape the punctuation of a name.
      if (!writesTag(written.replace(/\\([!-/:-@[-`{-~])/g, "$1"), tag)) return [];
      last = end;
      const nameEnd = tag.effort ? start + written.indexOf(NBSP) : end;
      return [{ start, nameEnd, end, tag }];
    });
}

/** Tags with their places as one list: one entry for a model and effort, in the order of the text. */
export function tagRecords(
  places: ReadonlyArray<{ start: number; end: number; tag: ModelTag }>,
): ModelTag[] {
  const records = new Map<string, ModelTag & { at: Array<[number, number]> }>();
  for (const { start, end, tag } of places) {
    const key = modelTagKey(tag);
    const record = records.get(key) ?? { ...tag, at: [] };
    record.at.push([start, end]);
    records.set(key, record);
  }
  return [...records.values()];
}

/** The tags for a text that starts `by` characters later; a tag outside of `length` goes away. */
export function shiftTags(
  tags: readonly ModelTag[],
  by: number,
  length = Number.POSITIVE_INFINITY,
): ModelTag[] {
  return tags.flatMap((tag) => {
    const at = (tag.at ?? [])
      .map(([start, end]): [number, number] => [start + by, end + by])
      .filter(([start, end]) => start >= 0 && end <= length);
    return at.length ? [{ ...tag, at }] : [];
  });
}

type Place = { start: number; end: number };
type Marks = readonly [first: string, last: string];

/** Where `change` puts one tag of a text, or null when it cuts the tag out. */
function movedPlace(
  text: string,
  { start, end }: Place,
  [first, last]: Marks,
  change: (text: string) => string,
) {
  const moved = change(
    `${text.slice(0, start + 1)}${first}${text.slice(start + 1, end - 1)}${last}${text.slice(end - 1)}`,
  );
  const at = moved.indexOf(first);
  return at < 0 ? null : { start: at - 1, end: moved.indexOf(last) };
}

/**
 * The tags of a text after `change` cuts, joins or trims it, with their places in the result.
 *
 * This and `restoreTags` are the only rule for a change of a text that has tags. Do not look for
 * the new text in the old one: a block can go out of the middle, and a name can stand twice.
 * `change` runs once for each tag on a text with a mark in that tag, so it must only move text and
 * not look at the length.
 */
export function moveTags(
  text: string,
  tags: readonly ModelTag[] | undefined,
  change: (text: string) => string,
): ModelTag[] {
  if (!tags?.length) return [];
  const marks = freeMarks(2, text, change(text)) as Marks | null;
  if (!marks) return [];
  return tagRecords(
    placedTags(text, tags).flatMap((place) => {
      const moved = movedPlace(text, place, marks, change);
      return moved ? [{ ...moved, tag: place.tag }] : [];
    }),
  );
}

/** The tags of a message that got text before it, such as the answers to late questions. */
export function tagsAfter(message: Message, tags: readonly ModelTag[] | undefined, whole: Message): ModelTag[] {
  const { text } = asWritten(message);
  const before = asWritten(whole).text.slice(0, -text.length);
  return text ? moveTags(text, tags, (own) => before + own) : [];
}

/** The reverse of `moveTags`: tags with places in `change(text)` get their places in `text`. */
export function restoreTags(
  text: string,
  tags: readonly ModelTag[] | undefined,
  change: (text: string) => string,
): ModelTag[] {
  if (!tags?.length) return [];
  const changed = change(text);
  const marks = freeMarks(2, text, changed) as Marks | null;
  if (!marks) return [];
  return tagRecords(
    placedTags(changed, tags).flatMap(({ start, end, tag }) => {
      const written = changed.slice(start, end);
      for (let at = text.indexOf(written); at >= 0; at = text.indexOf(written, at + 1)) {
        const place = { start: at, end: at + written.length };
        if (movedPlace(text, place, marks, change)?.start === start) return [{ ...place, tag }];
      }
      return [];
    }),
  );
}

/** Whether two lists hold the same tags at the same places. */
export const sameTags = (a: readonly ModelTag[], b: readonly ModelTag[]) =>
  a === b ||
  (a.length === b.length &&
    a.every((tag, i) => {
      const other = b[i]!;
      return modelTagKey(tag) === modelTagKey(other) && String(tag.at) === String(other.at);
    }));

/**
 * A Markdown text with a mark in each tag, so that a Markdown parser carries the tags to its
 * result. The marks stand after the "@" and before the last character: there they do not change
 * how Markdown reads the text around the tag.
 */
export function markTags(
  text: string,
  tags: readonly ModelTag[] | undefined,
): { source: string; places: ModelToken[] } {
  const places = hasTagMark(text) ? [] : placedTags(text, tags);
  let source = "";
  let from = 0;
  for (const { start, end } of places) {
    const last = end - (text[end - 2] === "\\" ? 2 : 1);
    source += `${text.slice(from, start + 1)}${TAG_START}${text.slice(start + 1, last)}${TAG_LAST}`;
    from = last;
  }
  return { source: source + text.slice(from), places };
}

/** Whether a text has one of the marks of `markTags`. */
export const hasTagMark = (text: string) => text.includes(TAG_START) || text.includes(TAG_LAST);

/** The text without the marks of `markTags`. */
export const withoutTagMarks = (text: string) => text.replace(/[\ufdd0\ufdd1]/g, "");

/** Ties a tag in the text to its hover card. */
export const modelTagKey = ({ value, effort }: ModelTag) => `model:${value}:${effort ?? ""}`;

/** The hover cards of tags, in the form a skill's card has: the name, the source and the effort. */
export function modelTagCards(tags: readonly ModelTag[]): SkillMention[] {
  return tags.map((tag) => ({
    name: modelTagKey(tag),
    description: tag.effort
      ? `${tag.label} · ${msg("agent.model_menu.effort_label")}: ${effortLabel(tag.effort)}`
      : tag.label,
  }));
}
