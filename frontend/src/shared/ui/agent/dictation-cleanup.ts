/**
 * What offline dictation does to the finished words before they go to the message box: the user's own word list,
 * and the removal of hesitation sounds and repeated words. It is all rules on this computer. No text goes to a model.
 */

export interface DictationWord {
  /** The spelling to write. */
  term: string;
  /** What the recogniser hears instead. */
  aliases: readonly string[];
}

/** The engine's own limits for the list. */
export const WORDS_MAX = 100;
export const ALIASES_MAX = 8;
export const WORD_LENGTH_MAX = 50;

/** Two spellings with one key are the same word. */
export const spellingKey = (text: string) => text.trim().normalize("NFC").toLocaleLowerCase();

const SOUNDS_ALWAYS = "uh|uhm|umm|uhh|uhhh|ehh|ehm|ahm|hmm|hm|mmm";
// Only in their language: "um" is a real word in German and Portuguese.
const SOUNDS: Readonly<Record<string, string>> = {
  en: "um|ah|eh",
  de: "äh|ähm",
  fr: "euh",
  pl: "yyy|yyyy|eee|eeee",
  // eslint-disable-next-line no-restricted-syntax -- the sounds that a person says, not interface text
  he: "אה|אהה|אההה|אהמ|אממ|אמממ|אממם|ממ|ממם|מממ|המ|הממ|הממם",
};
const LETTER = "[\\p{L}\\p{M}\\p{N}_]";
const GAP = "[^\\S\\r\\n]";
const SENTENCE_END = /(?:^|[\r\n]|[.!?…]["'”’)]*)\s*$/u;
// Stands where a sentence lost its first word, until the next word gets the capital letter.
const LOST_START = "\u0000";

/** Takes the hesitation sounds out, with the commas and stops that belong to them. */
export function removeHesitation(text: string, language: string): string {
  const own = SOUNDS[language.split(/[-_]/, 1)[0]!.toLowerCase()];
  const sound = `(?:${SOUNDS_ALWAYS}${own ? `|${own}` : ""})(?![.'’-]?${LETTER})`;
  const pattern = new RegExp(
    `((?:${GAP}*,)*${GAP}*)(?<!${LETTER}['’-]?)(${sound}(?:[,…]*${GAP}*,?${GAP}*${sound})*),?([.!?…]*)`,
    "giu",
  );
  return text
    .replace(pattern, (_match, before: string, sounds: string, stop: string, at: number) => {
      if (SENTENCE_END.test(text.slice(0, at)) && !before.includes(",")) {
        const first = sounds[0]!;
        return before + (first !== first.toLowerCase() ? LOST_START : "");
      }
      // "Wait um... no" keeps the pause of the speaker.
      return stop || before;
    })
    .replace(new RegExp(`${LOST_START}(\\s*)(\\p{L}?)`, "gu"), (_match, gap: string, letter: string) => gap + letter.toUpperCase())
    .replace(new RegExp(`${GAP}{2,}`, "gu"), " ")
    .replace(new RegExp(`${GAP}*([\\r\\n])${GAP}*`, "gu"), "$1")
    .trim();
}

/**
 * Writes a word once when it stands twice or more with only a space between: "the the plan" is "the plan".
 * A pause mark between two words is meant ("no, no"), and so are numbers, so both stay.
 */
export function removeRepeats(text: string): string {
  return text.replace(
    new RegExp(`(?<!${LETTER}['’-]?)([\\p{L}\\p{M}]+(?:['’-][\\p{L}\\p{M}]+)*)(?:${GAP}+\\1)+(?![.'’-]?${LETTER})`, "giu"),
    "$1",
  );
}

const matchKey = (text: string) => spellingKey(text).replace(/[^\p{L}\p{M}\p{N}]+/gu, "");
const isLatin = (key: string) => /^[a-z0-9]+$/.test(key);

const SOUND_CLASS: Readonly<Record<string, string>> = Object.fromEntries(
  ["bfpv", "cgjkqsxz", "dt", "l", "mn", "r"].flatMap((letters, index) => [...letters].map((letter) => [letter, `${index + 1}`])),
);

/** The Soundex code: words that sound alike in English share it. */
function soundOf(key: string): string {
  let code = key[0] ?? "";
  let last = SOUND_CLASS[code] ?? "";
  for (const letter of key.slice(1)) {
    const next = SOUND_CLASS[letter] ?? "";
    if (next && next !== last) code += next;
    last = next;
  }
  return code.padEnd(4, "0").slice(0, 4);
}

/** How many letters to change, add or take out to make `a` into `b`. */
function distance(a: string, b: string): number {
  let row = Array.from({ length: b.length + 1 }, (_, index) => index);
  for (let i = 1; i <= a.length; i += 1) {
    const next = [i];
    for (let j = 1; j <= b.length; j += 1)
      next[j] = Math.min(next[j - 1]! + 1, row[j]! + 1, row[j - 1]! + (a[i - 1] === b[j - 1] ? 0 : 1));
    row = next;
  }
  return row[b.length]!;
}

const NEAR_LENGTH_MIN = 4;
const NEAR_MAX = 0.18;
const SAME_SOUND = 0.3;

/** 0 is the same word. Null is another word. */
function closeness(heard: string, term: string, joined: boolean): number | null {
  if (heard === term) return 0;
  if (!isLatin(heard) || !isLatin(term) || Math.min(heard.length, term.length) < NEAR_LENGTH_MIN) return null;
  const longest = Math.max(heard.length, term.length);
  if (Math.abs(heard.length - term.length) > Math.max(2, longest / 4)) return null;
  const alike = soundOf(heard) === soundOf(term);
  // Two heard words are one term only when they sound like it, or a neighbour goes missing.
  if (joined && !alike) return null;
  const score = (distance(heard, term) / longest) * (alike ? SAME_SOUND : 1);
  return score < NEAR_MAX ? score : null;
}

function inCaseOf(heard: string, term: string): string {
  const first = heard[0] ?? "";
  // A term with its own capitals (iOS) keeps them.
  return first !== first.toLowerCase() && term === term.toLowerCase() ? term[0]!.toUpperCase() + term.slice(1) : term;
}

/** Writes the terms of the list where the recogniser wrote an alias, another case or a near spelling. */
export function applyWordList(text: string, list: readonly DictationWord[]): string {
  const exact = new Map<string, string>();
  const terms: Array<{ key: string; term: string }> = [];
  let longest = 1;
  for (const { term, aliases } of list) {
    for (const spelling of [term, ...aliases]) {
      const key = matchKey(spelling);
      // "C#" without its sign is the letter "c", and would take every "c".
      if (!key || (key.length < 2 && key !== spellingKey(spelling))) continue;
      if (!exact.has(key)) exact.set(key, term);
      longest = Math.max(longest, spelling.trim().split(/[\s-]+/).length);
    }
    if (exact.get(matchKey(term)) === term) terms.push({ key: matchKey(term), term });
  }
  if (exact.size === 0) return text;

  const words = [...text.matchAll(new RegExp(`${LETTER}+(?:['’.-]${LETTER}+)*`, "gu"))].map((match) => ({
    start: match.index,
    end: match.index + match[0].length,
  }));
  let result = "";
  let done = 0;
  for (let i = 0; i < words.length; i += 1) {
    let best: { score: number; last: number; term: string; suffix: string } | null = null;
    // One more than the longest spelling, because the recogniser also splits a word in two.
    for (let last = i; last < Math.min(words.length, i + longest + 1); last += 1) {
      if (last > i && !/^[^\S\r\n]+$/u.test(text.slice(words[last - 1]!.end, words[last]!.start))) break;
      const heard = text.slice(words[i]!.start, words[last]!.end);
      for (const suffix of new Set(["", /['’]s$/iu.exec(heard)?.[0] ?? ""])) {
        const key = matchKey(suffix ? heard.slice(0, -suffix.length) : heard);
        const known = exact.get(key);
        const found = known !== undefined
          ? [{ score: 0, term: known }]
          : terms.flatMap(({ key: termKey, term }) => {
              const score = closeness(key, termKey, last > i);
              return score === null ? [] : [{ score, term }];
            });
        for (const { score, term } of found)
          if (!best || score < best.score || (score === best.score && last > best.last)) best = { score, last, term, suffix };
      }
    }
    if (!best) continue;
    const { start } = words[i]!;
    result += text.slice(done, start) + inCaseOf(text.slice(start), best.term) + best.suffix;
    done = words[best.last]!.end;
    i = best.last;
  }
  return result + text.slice(done);
}

/** The first problem of an entry beside the other entries of the list, or null. */
export function wordProblem(word: DictationWord, others: readonly DictationWord[]): "empty" | "long" | "many" | "twice" | "full" | null {
  const spellings = [word.term, ...word.aliases];
  if (spellings.some((each) => !each.trim())) return "empty";
  if (spellings.some((each) => each.length > WORD_LENGTH_MAX)) return "long";
  if (word.aliases.length > ALIASES_MAX) return "many";
  const keys = spellings.map(spellingKey);
  const taken = new Set(others.flatMap(({ term, aliases }) => [term, ...aliases].map(spellingKey)));
  if (new Set(keys).size < keys.length || keys.some((key) => taken.has(key))) return "twice";
  return others.length >= WORDS_MAX ? "full" : null;
}

let words: readonly DictationWord[] = [];

/** The engine keeps the list. The app gives it here when it reads or changes it. */
export function setDictationWords(list: readonly DictationWord[]): void {
  words = list;
}

/** Everything that offline dictation does to finished words. */
export function cleanDictation(text: string, language: string, hesitation: boolean, repeats = false): string {
  // The sounds go first: "the um the" is a repeat only without its "um".
  const spoken = hesitation ? removeHesitation(text, language) : text;
  return applyWordList(repeats ? removeRepeats(spoken) : spoken, words);
}
