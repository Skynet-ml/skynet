/** Pairs the spoken words with the words that the reply shows. */
import type { ReadPlace } from "./reader";

export interface SpokenWord {
  piece: number;
  /** Where the word starts in its piece. */
  char: number;
  text: string;
}

// How far the shown reply may be ahead: a table, a formula or a link that is said in other words.
const AHEAD = 60;

export const spokenWords = (pieces: ReadPlace["pieces"]): SpokenWord[] =>
  pieces.flatMap((piece, index) =>
    [...piece.matchAll(/\S+/g)].map((match) => ({
      piece: index,
      char: match.index,
      text: match[0],
    })),
  );

const plain = (word: string) => word.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");

/** For each spoken word, the index of its shown word, or null when the reply shows it differently. */
export function matchWords(spoken: readonly string[], shown: readonly string[]): Array<number | null> {
  const said = spoken.map(plain);
  const seen = shown.map(plain);
  let next = 0;
  let started = false;
  return said.map((word, index) => {
    if (!word) return null;
    // The steps of the agent can stand before its words, so the first match can be far down.
    const last = started ? Math.min(next + AHEAD, seen.length) : seen.length;
    for (let at = next; at < last; at += 1) {
      if (seen[at] !== word) continue;
      // A word such as "the" is in many places. Away from the next place, two words must agree.
      const after = said[index + 1];
      if ((!started || at > next) && after && seen[at + 1] !== after) continue;
      started = true;
      next = at + 1;
      return at;
    }
    return null;
  });
}

/** The spoken word at a place: the last one that starts at or before it. */
export function wordAt(words: readonly SpokenWord[], place: ReadPlace): number {
  const { char } = place;
  if (char === null) return -1;
  return words.findLastIndex((word) => word.piece === place.piece && word.char <= char);
}
