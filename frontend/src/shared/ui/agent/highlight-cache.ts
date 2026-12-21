/**
 * The last highlight results of chat code blocks, as ChatGPT keeps them: a
 * block that scrolls back into view or renders again does not parse again.
 */

import type { CodeToken } from "./markdown-highlight";

/** The cache keeps this many results and drops the least recently used. */
export const HIGHLIGHT_CACHE_SIZE = 100;

const cache = new Map<string, CodeToken[]>();

const key = (language: string, code: string) => `${language}\n${code}`;

/**
 * Find a cached result, and mark it as the most recently used.
 *
 * Args:
 *   language: The language the code was highlighted as.
 *   code: The highlighted text.
 *
 * Returns:
 *   The tokens, or null when the cache has none.
 */
export function cachedHighlight(language: string, code: string): CodeToken[] | null {
  const k = key(language, code);
  const tokens = cache.get(k);
  if (!tokens) return null;
  // A Map iterates in insertion order, so a re-insert moves the entry to the newest end.
  cache.delete(k);
  cache.set(k, tokens);
  return tokens;
}

/**
 * Find a cached result without marking it as used, for a render, which must
 * not change shared state.
 *
 * Args:
 *   language: The language the code was highlighted as.
 *   code: The highlighted text.
 *
 * Returns:
 *   The tokens, or null when the cache has none.
 */
export function peekHighlight(language: string, code: string): CodeToken[] | null {
  return cache.get(key(language, code)) ?? null;
}

/**
 * Keep a result, and drop the least recently used one past the limit.
 *
 * Args:
 *   language: The language the code was highlighted as.
 *   code: The highlighted text.
 *   tokens: The result.
 */
export function cacheHighlight(language: string, code: string, tokens: CodeToken[]): void {
  const k = key(language, code);
  cache.delete(k);
  cache.set(k, tokens);
  if (cache.size > HIGHLIGHT_CACHE_SIZE) cache.delete(cache.keys().next().value!);
}
