// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { pullBase } from "../../shared/lib/pull-links.ts";
import type { LinkedPrompt, PromptLinkContext, PromptLinkError } from "./types";

// The rules come from T3 Code (packages/shared/src/promptLinks.ts).
// Copyright (c) 2026 T3 Tools Inc., MIT License.

export const PROMPT_LINK_MAX = 8_000;

const REPO = /^[A-Za-z0-9][A-Za-z0-9_-]{0,38}\/(?!\.+$)[A-Za-z0-9._-]{1,100}$/;
/** `owner/name/123` and `owner/name#123` are short for GitHub. */
const SHORT_PULL = /^([^/\s#:]+\/[^/\s#]+)[/#](\d+)$/;
const GITHUB_PULL = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)$/;
// Control and format characters, also the blank Hangul fillers, that a person cannot see.
const HIDDEN = /(?![\t\n])[\p{Cc}\p{Cf}\u034F\u115F\u1160\u3164\uFFA0\u{E0100}-\u{E01EF}]/gu;
/** A joiner between two emoji is part of the picture. */
const EMOJI_JOINER =
  /(?<=\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)\u200D(?=\p{Extended_Pictographic})/gu;

/**
 * The link that opens this text as a draft; null when there is no text or it is too long.
 * The text goes after the `#`: a browser never sends that part, so no server log can hold it.
 */
export function makePromptLink(
  origin: string,
  prompt: string,
  context: PromptLinkContext = {},
): string | null {
  const text = prompt.trim();
  if (!text || text.length > PROMPT_LINK_MAX) return null;
  const params = new URLSearchParams({ prompt: text });
  for (const key of ["repo", "cli", "model"] as const)
    if (context[key]) params.set(key, context[key]);
  return `${origin}/new#${params}`;
}

/**
 * The link of a prompt that opens the desktop app: a page of the hosted site gives it to the system.
 * The staging site has its own app with its own scheme.
 */
export function makeAppLink(hostname: string, { text, repo, cli, model, pull, chat }: LinkedPrompt): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({ prompt: text, repo, cli, model, pr: pull?.url, chat })) if (value) params.set(key, value);
  return `${hostname.startsWith("staging.") ? "skynet-staging" : "skynet"}://new?${params}`;
}

function readPull(value: string): LinkedPrompt["pull"] | null {
  const [, repo = "", number] = SHORT_PULL.exec(value) ?? [];
  const url = number ? REPO.test(repo) && `https://github.com/${repo}/pull/${number}` : pullBase(value);
  if (!url) return null;
  const [, path, id] = GITHUB_PULL.exec(url) ?? [];
  return { url, name: path ? `${path}#${id}` : url.replace(/^https?:\/\//, "") };
}

/** Read the `location.hash` of a link that somebody opened. The text is never trusted: hidden characters go away. */
export function readPromptLink(
  hash: string,
): { ok: true; prompt: LinkedPrompt } | { ok: false; error: PromptLinkError } {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const raw = params.get("prompt") ?? "";
  if (raw.length > PROMPT_LINK_MAX) return { ok: false, error: "too_long" };
  const lines = raw.replace(/\r\n?|[\u2028\u2029]/g, "\n");
  let hidden = 0;
  const joiners = new Set([...lines.matchAll(EMOJI_JOINER)].map((match) => match.index));
  const text = lines
    .replace(HIDDEN, (character, at: number) => {
      if (joiners.has(at)) return character;
      hidden += 1;
      return "";
    })
    .trim();
  const read = (key: string) => params.get(key)?.trim() || undefined;
  const pr = read("pr");
  if (!text && (hidden || !pr)) return { ok: false, error: hidden ? "only_hidden" : "no_text" };
  if (pr) {
    const pull = readPull(pr);
    return pull ? { ok: true, prompt: { text, hidden, pull } } : { ok: false, error: "bad_pull" };
  }
  const chat = read("chat");
  if (chat) return { ok: true, prompt: { text, hidden, chat } };
  const repo = read("repo");
  if (repo && !REPO.test(repo)) return { ok: false, error: "bad_repo" };
  return { ok: true, prompt: { text, hidden, repo, cli: read("cli"), model: read("model") } };
}
