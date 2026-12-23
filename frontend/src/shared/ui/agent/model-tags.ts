/**
 * A tagged model as plain text, as a picked skill is `$name`: `@Opus 5.5`, or with an effort
 * `@Opus 5.5 High`, where a no-break space joins the effort. The draft holds the whole tag, so
 * a second composer or a saved draft needs only the text and the models to read it back.
 * `TagPins` say which model a name in the text was written for: another host can get a model
 * with the same name later. A tag that does not name one model and effort is never guessed.
 * Only text that the user typed or picked can tag: the answers part of a message tags nothing,
 * and `asPlainText` breaks the tags of a text that came from elsewhere.
 */

import { EFFORT_WORDS } from "@/shared/lib/generated/effort-words";
import { effortLabel } from "@/shared/lib/model-efforts";
import { msg } from "@/shared/lib/messages";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { HOST_CLI_PROVIDERS } from "../../lib/cli-providers.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { LAB_NAMES } from "../../lib/model-provider.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { answersEnd } from "./answers-text.ts";
import type { SkillMention } from "./file-mentions";
import type { ModelTag } from "./types";

const NBSP = "\u00a0";
const WORD_JOINER = "\u2060";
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
  /** The names in the text that were written for this model. */
  pinned?: readonly string[];
  /** The model left the list; only a pin still names it, and nothing can tag it. */
  gone?: boolean;
}

/** A model that left the list. A menu does not list it. */
export interface GoneModel extends TaggableModel {
  name: string;
  source: string;
  gone: true;
}

/** The model id that each name in a text was written for, as plain data to store with the text. */
export type TagPins = Readonly<Record<string, string>>;

/** One tag in a text: `nameEnd` is the end of "@name", `end` the end of the effort. */
export interface ModelToken {
  start: number;
  nameEnd: number;
  end: number;
  tag: ModelTag;
}

/** A tag as written; `problem` says that its model or its effort is not one of the list's. */
type WrittenTag = ModelToken & { problem: boolean };

const names = (model: TaggableModel) => (model.name ? [model.label, model.name] : [model.label]);
const joined = (label: string) => label.replace(/\s/g, NBSP);
const effortWord = (level: string) => joined(effortLabel(level));
const escapeRegExp = (text: string) => text.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

const EFFORT_NAMES = Object.entries(EFFORT_WORDS)
  .flatMap(([level, words]) => [level, ...words].map((word) => ({ level, word: joined(word) })))
  .sort((a, b) => b.word.length - a.word.length);

/** Whether a name can end here: "@GPT-6" is no tag inside "@GPT-6.1" or "@GPT-6x". */
const endsAt = (text: string, at: number) => !/^[.\-_/:]*[\p{L}\p{M}\p{N}]/u.test(text.slice(at));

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

/** The " · Claude Code" after a name, for a source that a host can have. Other text is no source. */
function sourceAt(text: string, at: number, models: readonly TaggableModel[]): string {
  if (!text.startsWith(" · ", at)) return "";
  const listed = models.map(({ label }) => label.slice(label.lastIndexOf(" · ") + 3));
  const credits = msg("agent.model_menu.group_credits");
  const known = [...listed, credits, ...Object.values(HOST_CLI_PROVIDERS), ...Object.values(LAB_NAMES)];
  const hit = known
    .sort((a, b) => b.length - a.length)
    .find((source) => standsAt(text, at + 3, source));
  return hit ? text.slice(at, at + 3 + hit.length) : "";
}

/** The one model that a written name means: its pin, then its full label, then its only owner. */
function modelNamed(name: string, models: readonly TaggableModel[]): TaggableModel | undefined {
  const only = (found: TaggableModel[]) => (found.length === 1 ? found[0] : undefined);
  return (
    only(models.filter((model) => model.pinned?.some((pin) => same(pin, name)))) ??
    only(models.filter((model) => same(model.label, name))) ??
    only(models.filter((model) => names(model).some((n) => same(n, name))))
  );
}

/** Find each tag in a plain text, the longest name first, also one that has a problem. */
function writtenTags(text: string, models: readonly TaggableModel[]): WrittenTag[] {
  if (!models.length || !text.includes("@")) return [];
  const known = models
    .flatMap((model) => [...names(model), ...(model.pinned ?? [])])
    .sort((a, b) => b.length - a.length);
  const out: WrittenTag[] = [];
  for (const m of text.matchAll(new RegExp(`(?<=${BEFORE_TAG})@`, "g"))) {
    const start = m.index;
    if (start < (out.at(-1)?.end ?? 0)) continue;
    const name = known.find((n) => standsAt(text, start + 1, n));
    if (!name) continue;
    const model = modelNamed(name, models);
    const nameEnd = start + 1 + name.length;
    // "@Opus 5.5 · Claude" when that host left the list: not the Opus 5.5 of another host.
    const source = sourceAt(text, nameEnd, models);
    const effort = effortAt(text, nameEnd + source.length);
    const { value, label } = model ?? { value: "", label: name };
    out.push({
      start,
      nameEnd,
      end: effort?.end ?? nameEnd + source.length,
      tag: effort?.level ? { value, label, effort: effort.level } : { value, label },
      problem:
        !model ||
        !!model.gone ||
        !!source ||
        (!!effort && !(effort.level && model.efforts?.includes(effort.level))),
    });
  }
  return out;
}

/** Find each tag in a plain text, the longest name first. */
export function modelTokens(text: string, models: readonly TaggableModel[]): ModelToken[] {
  return writtenTags(text, models)
    .filter(({ problem }) => !problem)
    .map(({ start, nameEnd, end, tag }) => ({ start, nameEnd, end, tag }));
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

/** A text that the user did not write in the composer, with each "@name" broken so that it tags nothing. */
export function asPlainText(text: string, models: readonly TaggableModel[]): string {
  if (!models.length || !text.includes("@")) return text;
  // Markdown can escape the punctuation of a name.
  const known = models
    .flatMap((model) => [...names(model), ...(model.pinned ?? [])])
    .map((name) => [...name].map((c) => `\\\\?${escapeRegExp(c)}`).join(""));
  const tag = new RegExp(`(?<=(?:${BEFORE_TAG})\\\\?)@(?=${known.join("|")})`, "giu");
  return text.replace(tag, `@${WORD_JOINER}`);
}

/** The user's own text of a Markdown draft, with no escapes and no code, which tags nothing. */
const plainText = (markdown: string) =>
  markdown
    .slice(answersEnd(markdown))
    .replace(/^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[`~]*[ \t]*$|$(?![\s\S]))/gm, "`")
    .replace(/(?<![\\`])(`+)(?!`)[\s\S]*?[^`]\1(?!`)/g, "`")
    .replace(/\\([!-/:-@[-`{-~])/g, "$1");

/** The distinct tags of a Markdown draft, in order. Code tags nothing. */
export function modelTagsIn(markdown: string, models: readonly TaggableModel[]): ModelTag[] {
  if (!models.length || !markdown.includes("@")) return [];
  const seen = new Set<string>();
  return modelTokens(plainText(markdown), models).flatMap(({ tag }) => {
    const key = `${tag.value}\n${tag.effort ?? ""}`;
    if (seen.has(key)) return [];
    seen.add(key);
    return [tag];
  });
}

/** The first tag of a Markdown draft that names no model and effort of the list, as written. */
export function unclearTagIn(markdown: string, models: readonly TaggableModel[]): string | null {
  const text = plainText(markdown);
  const found = writtenTags(text, models).find(({ problem }) => problem);
  return found ? text.slice(found.start, found.end) : null;
}

/** The pins that `withPins` put in a list. */
export const pinsOf = (models: readonly TaggableModel[]): TagPins =>
  Object.fromEntries(
    models.flatMap(({ value, pinned = [] }) => pinned.map((name) => [name, value])),
  );

/** The pins after the user picks `model` for the tag `token`: its name now means that model. */
export function pickPins(pins: TagPins, token: string, model: TaggableModel): TagPins {
  const name = token.slice(1).split(NBSP)[0]!;
  const others = Object.entries(pins).filter(([pin]) => !same(pin, name));
  return Object.fromEntries([...others, [name, model.value]]);
}

/** The pins of a Markdown draft: each name in it, with the model it means or meant before. */
export function tagPinsIn(markdown: string, models: readonly TaggableModel[]): TagPins {
  const text = plainText(markdown);
  return Object.fromEntries(
    writtenTags(text, models)
      .filter(({ tag }) => tag.value)
      .map(({ start, nameEnd, tag }) => [text.slice(start + 1, nameEnd), tag.value]),
  );
}

/** The models with the names pinned to them, and an entry for each pinned model that left. */
export function withPins<T extends TaggableModel>(
  models: readonly T[],
  pins: TagPins,
): Array<T | GoneModel> {
  const entries = Object.entries(pins);
  if (!entries.length) return [...models];
  const listed = new Set(models.map((model) => model.value));
  return [
    ...models.map((model) => {
      const pinned = entries.flatMap(([name, value]) => (value === model.value ? [name] : []));
      return pinned.length ? { ...model, pinned } : model;
    }),
    ...entries
      .filter(([, value]) => !listed.has(value))
      .map(([name, value]): GoneModel => ({
        value,
        label: name,
        name,
        source: "",
        pinned: [name],
        gone: true,
      })),
  ];
}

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

/** The models that a sent message's own tags name, as its text writes them. */
export function storedModels(tags: readonly ModelTag[], text: string): TaggableModel[] {
  const stored = new Map<string, TaggableModel>();
  for (const { value, label } of tags) {
    if (stored.has(value)) continue;
    const efforts = tags.flatMap((tag) => (tag.value === value && tag.effort ? [tag.effort] : []));
    const cut = label.lastIndexOf(" · ");
    const name = cut > 0 ? label.slice(0, cut) : undefined;
    stored.set(value, { value, label, name, efforts: [...new Set(efforts)] });
  }
  // Of two hosts with one name, the text can hold one label and one bare name: the bare name
  // is the other host's.
  const content = plainText(text).toLowerCase();
  const models = [...stored.values()];
  const bare = models.filter(({ name, label }) => name && !content.includes(`@${label.toLowerCase()}`));
  return models.map((model) =>
    bare.includes(model) && bare.every((other) => other === model || !same(other.name!, model.name!))
      ? { ...model, pinned: [model.name!] }
      : model,
  );
}

/**
 * A sent message's text with each stored tag in it. A message from before the
 * tags were text has only the plain name, or nothing when the user removed it.
 */
export function withStoredTags(text: string, tags: readonly ModelTag[] | undefined): string {
  if (!tags?.length) return text;
  const own = answersEnd(text);
  if (own) {
    const rest = text.slice(own).trimStart();
    const marked = withStoredTags(rest, tags);
    return marked === rest ? text : `${text.slice(0, own)}\n\n${marked}`;
  }
  const models = storedModels(tags, text);
  const has = (draft: string, value: string) =>
    modelTagsIn(draft, models).some((tag) => tag.value === value);
  return tags.reduce((draft, tag) => {
    if (has(draft, tag.value)) return draft;
    const model = models.find((m) => m.value === tag.value)!;
    for (const name of names(model).sort((a, b) => b.length - a.length)) {
      // A saved draft can escape the punctuation of a name.
      const pattern = [...name].map((c) => `\\\\?${escapeRegExp(c)}`).join("");
      const plain = new RegExp(`(?<=^|\\s)${pattern}(?![\\p{L}\\p{N}])`, "u");
      const marked = draft.replace(plain, (found) => `@${found}`);
      if (has(marked, tag.value)) return marked;
    }
    // A list, a quote, a heading or a code block must stay at the start of its line.
    const gap = /^\s*(?:[-*+>#|<]|\d+[.)]|`{3}|~{3})/.test(draft) ? "\n\n" : " ";
    return `${modelTokenText(model, models, tag.effort)}${gap}${draft}`;
  }, text);
}
