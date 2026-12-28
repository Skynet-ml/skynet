// The compaction wait's estimate. The summary call sends no progress of its
// own, so the percent follows how long the call takes for the text it reads.

// About 4 characters make a token.
const CHARS_PER_TOKEN = 4;
// The summary is about a sixth of what it reads, with a ceiling: the model
// writes a bounded summary however long the chat is.
const SUMMARY_SHARE = 0.15;
const MAX_SUMMARY_TOKENS = 2000;
// A typical summary model writes about 60 tokens a second, after a short start.
const TOKENS_PER_SECOND = 60;
const START_MS = 2000;

/**
 * Estimate how long a compaction takes.
 *
 * Args:
 *   sourceChars: The characters of the messages the compaction reads.
 *
 * Returns:
 *   The expected duration of the summary call, in milliseconds.
 */
export function compactionEstimateMs(sourceChars: number): number {
  const tokens = Math.max(0, sourceChars) / CHARS_PER_TOKEN;
  const summary = Math.min(MAX_SUMMARY_TOKENS, tokens * SUMMARY_SHARE);
  return START_MS + (summary / TOKENS_PER_SECOND) * 1000;
}
