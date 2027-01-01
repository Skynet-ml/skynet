/** The "@" menu's matching and insertion: models, then skills and files as in Codex. */

import type { ReactNode } from "react";

/** The "@query" the caret sits at the end of, or null when there is none. */
export function mentionAt(text: string, caret: number): { start: number; query: string } | null {
  const m = /(^|\s)[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]*@([^\s@]*)$/.exec(text.slice(0, caret));
  if (!m) return null;
  // A mention ends at whitespace, so a caret inside a word is not at its end.
  if (caret < text.length && !/\s/.test(text[caret]!)) return null;
  return { start: caret - m[2]!.length - 1, query: m[2]! };
}

/**
 * Paths that contain the query, file-name matches first, at most `limit`. A folder ends with "/".
 * A path that needs quotes and has one of its own is left out.
 */
export function matchMentions(paths: readonly string[], query: string, limit = 8): string[] {
  const q = query.toLowerCase();
  const rank = (path: string) => {
    const p = path.toLowerCase().replace(/\/$/, "");
    const name = p.slice(p.lastIndexOf("/") + 1);
    if (name.startsWith(q)) return 0;
    if (name.includes(q)) return 1;
    return p.includes(q) ? 2 : -1;
  };
  return paths
    .filter((path) => !/["\r\n]/.test(path))
    .map((path) => ({ path, r: rank(path) }))
    .filter((x) => x.r >= 0)
    .sort((a, b) => a.r - b.r)
    .slice(0, limit)
    .map((x) => x.path);
}

/** The text that names a path: "@path", or `@"my path"` when a space or an "@" would end it. */
export const pathToken = (path: string) => (/[\s@]/.test(path) ? `@"${path}"` : `@${path}`);

/** The text with the mention at `start` replaced by the path's token, and the caret after it. */
export function insertMention(
  text: string,
  caret: number,
  start: number,
  path: string,
): { text: string; caret: number } {
  const token = `${pathToken(path)} `;
  const rest = text.slice(caret).replace(/^ /, "");
  return { text: text.slice(0, start) + token + rest, caret: start + token.length };
}

/** An installed skill that the "@" menu lists. */
export interface SkillMention {
  name: string;
  description: string;
}

/**
 * Skills that match the query, name matches first, at most `limit`.
 * A pick puts "$name" in the draft, as Codex does, so a name with whitespace is left out.
 */
export function matchSkills(
  skills: readonly SkillMention[],
  query: string,
  limit = 6,
): SkillMention[] {
  const q = query.toLowerCase();
  const rank = (skill: SkillMention) => {
    const name = skill.name.toLowerCase();
    if (name.startsWith(q)) return 0;
    if (name.includes(q)) return 1;
    return skill.description.toLowerCase().includes(q) ? 2 : -1;
  };
  return skills
    .filter((skill) => !/\s/.test(skill.name))
    .map((skill) => ({ skill, r: rank(skill) }))
    .filter((x) => x.r >= 0)
    .sort((a, b) => a.r - b.r)
    .slice(0, limit)
    .map((x) => x.skill);
}

/** Another chat of the user that the "@" menu lists. */
export interface ChatMention {
  id: string;
  title: string;
}

/** Chats whose title contains the query, title starts first and else in the given order, at most `limit`. */
export function matchChats(chats: readonly ChatMention[], query: string, limit = 5): ChatMention[] {
  const q = plain(query);
  const rank = (chat: ChatMention) => {
    const title = plain(chat.title);
    return title.startsWith(q) ? 0 : title.includes(q) ? 1 : -1;
  };
  return chats
    .map((chat) => ({ chat, r: rank(chat) }))
    .filter((x) => x.r >= 0)
    .sort((a, b) => a.r - b.r)
    .slice(0, limit)
    .map((x) => x.chat);
}

/** The address of a chat. The agent reads the chat's id from it, and a click on it opens the chat. */
export const chatHref = (id: string) => `/chat?chat=${encodeURIComponent(id)}`;

/** A model that the "@" menu lists. */
export interface ModelMention {
  /** The model id a request sends. */
  value: string;
  name: string;
  /** Where it runs: its CLI, its saved key or Skynet credits. Empty when the list has one source. */
  source: string;
  /** The name with its source, unique in the list. */
  label: string;
  /** The effort levels a tag can choose, lowest first. Absent when the model has none. */
  efforts?: readonly string[];
  /** The level the model runs at when a tag names none. */
  defaultEffort?: string | null;
  /** Its row's logo. */
  icon?: ReactNode;
}

/** Lower case without accents, so "é" and "e" match. */
const plain = (text: string) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

/** Whether a word of the text starts with the part; the middle of a word is no match. */
const startsWord = (text: string, part: string) =>
  new RegExp(`(^|[^\\p{L}\\p{N}])${part.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&")}`, "u").test(text);

/**
 * Models that match the query, name matches first, at most `limit`. An empty
 * query lists the first `perSource` of each source, so every CLI shows.
 */
export function matchModels(
  models: readonly ModelMention[],
  query: string,
  limit = 8,
  perSource = 2,
): ModelMention[] {
  const q = plain(query);
  if (!q) {
    const seen = new Map<string, number>();
    return models
      .filter((model) => {
        const count = seen.get(model.source) ?? 0;
        seen.set(model.source, count + 1);
        return count < perSource;
      })
      .slice(0, limit);
  }
  // Every word of the query must start a word: "@opus:codex" means Opus of Codex. A hyphen splits
  // only as a second try, so "@gpt-6" finds the name that has it before every "gpt" with a "6".
  const matches = (separator: RegExp) => {
    const parts = q.split(separator).filter(Boolean);
    const rank = (model: ModelMention) => {
      const name = plain(model.name);
      const all = plain(`${model.name} ${model.source} ${model.value}`);
      if (!parts.length || !parts.every((part) => startsWord(all, part))) return -1;
      if (name.startsWith(parts[0]!)) return 0;
      return startsWord(name, parts[0]!) ? 1 : 2;
    };
    return models
      .map((model) => ({ model, r: rank(model) }))
      .filter((x) => x.r >= 0)
      .sort((a, b) => a.r - b.r)
      .slice(0, limit)
      .map((x) => x.model);
  };
  const found = matches(/[:/]/);
  return found.length ? found : matches(/[:/-]/);
}
