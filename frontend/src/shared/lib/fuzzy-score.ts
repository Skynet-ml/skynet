/**
 * Fuzzy scoring for the global search, in the style of an IDE file picker.
 * A query matches a text when its characters appear in order. A match that
 * starts at a word start or runs on scores high; a fragment that starts
 * inside a word costs points, so scattered letters do not match.
 * This file is import-free so node:test can load it.
 */

const WORD_START = 11;
const CONSECUTIVE = 7;
const MID_WORD = -2;
const PREFIX_BONUS = 5;
const EXACT_BONUS = 10;
// For each character, when the text holds the whole term in one piece.
const WHOLE_TERM = 2;

const WORD_CHAR = /[\p{L}\p{N}]/u;

/** True when a word starts at `index`: the text start, after a separator, or a camelCase hump. */
function isWordStart(text: string, index: number): boolean {
  if (index === 0) return true;
  const prev = text[index - 1]!;
  if (!WORD_CHAR.test(prev)) return true;
  const char = text[index]!;
  return char !== char.toLowerCase() && prev === prev.toLowerCase();
}

/**
 * Score how well `query` matches `text`.
 *
 * Args:
 *   query: One search term, without spaces.
 *   text: The text to search.
 *
 * Returns:
 *   A positive score for a match (higher is better), or 0 for no match.
 */
export function fuzzyScore(query: string, text: string): number {
  // The Turkish "İ" becomes two characters in lower case; "I" keeps the length and gives the same letter.
  const q = query.replaceAll("İ", "I").toLowerCase();
  const t = text.replaceAll("İ", "I").toLowerCase();
  // Some characters change length in lower case; then the indexes do not line up.
  if (!q || q.length > t.length || t.length !== text.length) return 0;

  let prev: number[] = [];
  for (let i = 0; i < q.length; i++) {
    const row = new Array<number>(t.length).fill(-Infinity);
    // The best score of the term so far that ends two or more characters back.
    let earlier = -Infinity;
    for (let j = i; j < t.length; j++) {
      if (i > 0 && j >= 2) earlier = Math.max(earlier, prev[j - 2]!);
      if (t[j] !== q[i]) continue;
      const start = isWordStart(text, j) ? WORD_START : MID_WORD;
      if (i === 0) {
        row[j] = start;
        continue;
      }
      const run = j >= 1 ? prev[j - 1]! + Math.max(CONSECUTIVE, start) : -Infinity;
      row[j] = Math.max(run, earlier + start);
    }
    prev = row;
  }
  let best = Math.max(...prev);
  if (best === -Infinity) return 0;
  // Without this, word starts spread over three words beat one whole word.
  if (t.includes(q)) best += WHOLE_TERM * q.length;
  if (t === q) best += EXACT_BONUS;
  else if (t.startsWith(q)) best += PREFIX_BONUS;
  return Math.max(best, 0);
}

/**
 * Score one searchable entry against a whole query.
 *
 * Args:
 *   query: The typed query; spaces separate its terms.
 *   label: The entry's main text. A match there counts double.
 *   extras: Other texts of the entry (description, keywords).
 *
 * Returns:
 *   The sum of each term's best score, or 0 when a term matches nothing.
 */
export function fuzzyScoreEntry(
  query: string,
  label: string,
  extras: ReadonlyArray<string | null | undefined> = [],
): number {
  let total = 0;
  for (const term of query.trim().split(/\s+/).filter(Boolean)) {
    let best = 2 * fuzzyScore(term, label);
    for (const extra of extras) if (extra) best = Math.max(best, fuzzyScore(term, extra));
    if (best <= 0) return 0;
    total += best;
  }
  return total;
}
