/**
 * A tagged model as plain text, as a picked skill is `$name`: `@Opus 5.5`, or with an effort
 * `@Opus 5.5 High`, where a no-break space joins the effort. The draft holds the whole tag, so
 * a second composer or a saved draft needs only the text and the models to read it back.
 */

import { effortLabel } from "@/shared/lib/model-efforts";
import { msg } from "@/shared/lib/messages";

import type { SkillMention } from "./file-mentions";
import type { ModelTag } from "./types";

const NBSP = "\u00a0";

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
  /** The effort of a word that names no level, as a level saved in another language. */
  savedEffort?: string;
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
const effortWord = (level: string) => effortLabel(level).replace(/\s/g, NBSP);
const escapeRegExp = (text: string) => text.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");

/** Whether a name can end here: "@GPT-6" is no tag inside "@GPT-6.1" or "@GPT-6x". */
const endsAt = (text: string, at: number) => !/^[.\-_/:]*[\p{L}\p{N}]/u.test(text.slice(at));

/** The effort written after a name, and where it ends. */
function effortAt(text: string, at: number, model: TaggableModel) {
  if (text[at] !== NBSP) return null;
  const word = /^[\p{L}\p{M}\p{N}]+(?:[\u00a0-][\p{L}\p{M}\p{N}]+)*/u.exec(text.slice(at + 1))?.[0];
  if (!word) return null;
  const level =
    model.efforts?.find((e) =>
      [e, effortWord(e)].some((w) => w.toLowerCase() === word.toLowerCase()),
    ) ?? model.savedEffort;
  return level ? { level, end: at + 1 + word.length } : null;
}

/** Find each tag in a plain text, the longest name first. */
export function modelTokens(text: string, models: readonly TaggableModel[]): ModelToken[] {
  if (!models.length || !text.includes("@")) return [];
  const known = models
    .flatMap((model) => names(model).map((name) => ({ model, name: name.toLowerCase() })))
    .sort((a, b) => b.name.length - a.name.length);
  const lower = text.toLowerCase();
  const out: ModelToken[] = [];
  // Markdown marks can touch a tag: "**@Opus 5.5**" is one, and so is "(@Opus 5.5)".
  for (const m of text.matchAll(/(?<=^|[\s*_~(["'])@/g)) {
    const start = m.index;
    if (start < (out.at(-1)?.end ?? 0)) continue;
    const hit = known.find(
      ({ name }) => lower.startsWith(name, start + 1) && endsAt(text, start + 1 + name.length),
    );
    if (!hit) continue;
    const { value, label } = hit.model;
    const nameEnd = start + 1 + hit.name.length;
    const effort = effortAt(text, nameEnd, hit.model);
    out.push({
      start,
      nameEnd,
      end: effort?.end ?? nameEnd,
      tag: effort ? { value, label, effort: effort.level } : { value, label },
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

/** The distinct tags of a Markdown draft, in order. Code tags nothing. */
export function modelTagsIn(markdown: string, models: readonly TaggableModel[]): ModelTag[] {
  if (!models.length || !markdown.includes("@")) return [];
  const text = markdown
    .replace(/^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[`~]*[ \t]*$|$(?![\s\S]))/gm, "`")
    .replace(/(?<![\\`])(`+)(?!`)[\s\S]*?[^`]\1(?!`)/g, "`")
    .replace(/\\([!-/:-@[-`{-~])/g, "$1");
  const seen = new Set<string>();
  return modelTokens(text, models).flatMap(({ tag }) => {
    const key = `${tag.value}\n${tag.effort ?? ""}`;
    if (seen.has(key)) return [];
    seen.add(key);
    return [tag];
  });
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

/** The models that a sent message's own tags name, then the other models. */
export function withStoredModels(
  tags: readonly ModelTag[],
  models: readonly TaggableModel[] = [],
): TaggableModel[] {
  const stored = new Map<string, TaggableModel>();
  for (const { value, label } of tags) {
    if (stored.has(value)) continue;
    const listed = models.find((model) => model.value === value);
    const efforts = tags.flatMap((tag) => (tag.value === value && tag.effort ? [tag.effort] : []));
    const cut = label.lastIndexOf(" · ");
    stored.set(value, {
      value,
      label,
      name: listed?.name ?? (cut > 0 ? label.slice(0, cut) : undefined),
      efforts: [...new Set([...efforts, ...(listed?.efforts ?? [])])],
      savedEffort: efforts.length === 1 ? efforts[0] : undefined,
    });
  }
  return [...stored.values(), ...models.filter((model) => !stored.has(model.value))];
}

/**
 * A sent message's text with each stored tag in it. A message from before the
 * tags were text has only the plain name, or nothing when the user removed it.
 */
export function withStoredTags(text: string, tags: readonly ModelTag[] | undefined): string {
  if (!tags?.length) return text;
  const models = withStoredModels(tags);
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
