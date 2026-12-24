/**
 * The Changes pane's draft model: each file's numbered diff rows, its line
 * counts, editing one line, and moving a line number across an edit. Pure,
 * so the pane and its tests share it.
 */

import {
  countChanges,
  fullDiffRows,
  numberRows,
  type NumberedRow,
} from "@/shared/ui/repo-files/diff-rows";

/** One file of the draft: what it held before the agent's changes, and what it holds now. */
export interface DraftFile {
  path: string;
  before: string;
  after: string;
}

/**
 * `next`, with each file whose texts did not change kept as its object in
 * `prev`, and `prev` itself when nothing changed. An agent write to one file
 * then does not redraw the rows of another.
 */
export function keepFiles(
  prev: readonly DraftFile[],
  next: readonly DraftFile[],
): readonly DraftFile[] {
  const byPath = new Map(prev.map((f) => [f.path, f]));
  const kept = next.map((f) => {
    const old = byPath.get(f.path);
    return old && old.before === f.before && old.after === f.after ? old : f;
  });
  return kept.length === prev.length && kept.every((f, i) => f === prev[i]) ? prev : kept;
}

/** Drop a text's final newline: it ends the last line, it is not an empty line of its own. */
export function body(text: string): string {
  return text.endsWith("\n") ? text.slice(0, -1) : text;
}

/**
 * Tell whether a file's text changed. A change of only the final newline
 * is not a change: the diff shows no line for it.
 *
 * Args:
 *   file: The text before and after.
 *
 * Returns:
 *   True when a line of the text changed.
 */
export function isChanged(file: Pick<DraftFile, "before" | "after">): boolean {
  return body(file.before) !== body(file.after);
}

// The tree, the totals and the open file read every changed file's diff on
// each render, so the current versions stay recent. Keyed by the new text
// first: many new files share the empty old text. Room for a large draft, but
// few old versions of a file that the user types in. SKY-628.
const DIFF_CACHE_SIZE = 100;
let diffCacheSize = DIFF_CACHE_SIZE;
const diffCache = new Map<string, Map<string, NumberedRow[]>>();

/**
 * Make room in the diff cache for every changed file. A cache smaller than
 * the files read in one render drops each entry just before its next read.
 *
 * Args:
 *   files: How many changed files the pane shows.
 */
export function fitDiffCache(files: number): void {
  diffCacheSize = Math.max(DIFF_CACHE_SIZE, files * 2);
}

/**
 * Diff a file's old and new text into numbered rows, reusing a recent result.
 *
 * Args:
 *   before: The old text.
 *   after: The new text.
 *
 * Returns:
 *   Every line of both texts, changes in place; the same array for the same
 *   two texts while it is cached.
 */
export function draftRows(before: string, after: string): NumberedRow[] {
  const byBefore = diffCache.get(after);
  const hit = byBefore?.get(before);
  if (byBefore) {
    // Move the entry to the end, so the oldest unused one leaves first.
    diffCache.delete(after);
    diffCache.set(after, byBefore);
  }
  if (hit) return hit;
  const lines = numberRows(fullDiffRows(body(before), body(after)));
  const entry = byBefore ?? new Map<string, NumberedRow[]>();
  if (entry.size >= 4) entry.delete(entry.keys().next().value!);
  entry.set(before, lines);
  diffCache.set(after, entry);
  while (diffCache.size > diffCacheSize) diffCache.delete(diffCache.keys().next().value!);
  return lines;
}

/**
 * Replace one line of a text, or delete it.
 *
 * Args:
 *   text: The file's text.
 *   line: The line's number, from 1.
 *   next: The new text of the line (it may hold more lines), or null to delete the line.
 *
 * Returns:
 *   The new text; it keeps the final newline when the old text had one.
 */
export function replaceLine(text: string, line: number, next: string | null): string {
  const lines = body(text).split("\n");
  // The final line of a file with no final newline has no line end of its own,
  // so it takes the file's.
  const last = !text.endsWith("\n") && line === lines.length;
  // Keep a CRLF file's line ends: the editor shows the line without its CR.
  const cr = (last ? text.includes("\r\n") : lines[line - 1]?.endsWith("\r")) ? "\r" : "";
  const added =
    next === null
      ? []
      : next
          .split("\n")
          .map((l, i, all) =>
            cr && !l.endsWith(cr) && !(last && i === all.length - 1) ? l + cr : l,
          );
  lines.splice(line - 1, 1, ...added);
  // The line before a deleted final line becomes the final line: it loses its line end.
  if (last && next === null && lines.length > 0) {
    lines[lines.length - 1] = lines[lines.length - 1]!.replace(/\r$/, "");
  }
  const joined = lines.join("\n");
  // Clearing the only line keeps it as an empty line; deleting it leaves no text.
  return text.endsWith("\n") && (joined !== "" || next !== null) ? `${joined}\n` : joined;
}

// The most steps one exact line match may take. It counts steps, not time, so
// two texts always give the same result. It takes about 0.1 s on a fast laptop.
const MATCH_STEPS = 60_000_000;
// Reading a line into the match's tables costs about as much as this many word steps.
const LINE_STEPS = 32;

/**
 * Count the lines that `a` and each start of `b` have in common, in order (the
 * longest common subsequence). One step handles 32 lines of `b`, so files of
 * many thousand lines stay fast (bit-parallel LCS, Hyyrö 2004).
 *
 * Args:
 *   a: The lines to look for, as numbers.
 *   b: The lines whose starts are counted, as numbers.
 *   low: The least that a line may move down; negative for up. Farther pairs may be left out.
 *   high: The most that a line may move down.
 *   work: The steps that are left; the count takes its own off.
 *
 * Returns:
 *   At index j, the count for the first j lines of `b`; null when no steps are left.
 */
function commonCounts(
  a: Int32Array,
  b: Int32Array,
  low: number,
  high: number,
  work: { left: number },
): Int32Array | null {
  work.left -= (a.length + b.length) * LINE_STEPS;
  if (work.left < 0) return null;
  // Where each line is in `b`: pairs of a word's index and the line's bits in
  // it. `next` skips the pairs that are too far up for the rest of `a`.
  const places = new Map<number, { at: number[]; next: number }>();
  b.forEach((line, j) => {
    const at = places.get(line)?.at;
    const word = j >>> 5;
    const bit = (1 << (j & 31)) >>> 0;
    if (!at) places.set(line, { at: [word, bit], next: 0 });
    else if (at[at.length - 2] === word) at[at.length - 1]! += bit;
    else at.push(word, bit);
  });
  // A bit is 0 where the count goes up by one.
  const row = new Uint32Array((b.length + 31) >>> 5).fill(0xffffffff);
  for (let i = 0; i < a.length; i++) {
    const place = places.get(a[i]!);
    if (!place) continue;
    const { at } = place;
    const first = Math.max(0, i + low) >>> 5;
    const last = Math.min(b.length - 1, i + high) >> 5;
    while (place.next < at.length && at[place.next]! < first) place.next += 2;
    let k = place.next;
    let carry = 0;
    let steps = 0;
    // A word with no match and no carry does not change.
    for (let w = at[k] ?? Infinity; w <= last; w = carry ? w + 1 : (at[k] ?? Infinity)) {
      const bits = at[k] === w ? at[k + 1]! : 0;
      if (bits) k += 2;
      const old = row[w]!;
      const sum = old + ((old & bits) >>> 0) + carry;
      row[w] = sum | (old & ~bits);
      carry = sum > 0xffffffff ? 1 : 0;
      steps++;
    }
    work.left -= steps;
    if (work.left < 0) return null;
  }
  const counts = new Int32Array(b.length + 1);
  for (let j = 0; j < b.length; j++) {
    counts[j + 1] = counts[j]! + (((row[j >>> 5]! >>> (j & 31)) & 1) ^ 1);
  }
  return counts;
}

/** Count the equal lines at the start of two texts, then at the end of the rest. */
function equalEnds<T>(a: ArrayLike<T>, b: ArrayLike<T>): [head: number, tail: number] {
  const most = Math.min(a.length, b.length);
  let head = 0;
  while (head < most && a[head] === b[head]) head++;
  let tail = 0;
  while (tail < most - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  return [head, tail];
}

/**
 * Pair the equal lines of two texts as a smallest diff does: cut off the equal
 * start and end, split the rest where both halves keep the most lines, and
 * repeat (Hirschberg 1975).
 *
 * Args:
 *   a: The old lines, as numbers.
 *   b: The new lines, as numbers.
 *   from: The index of the first line of `a` in its file.
 *   to: The index of the first line of `b` in its file.
 *   pair: Gets the new index of each old line that is kept.
 *   work: The steps that are left for the whole match.
 *
 * Returns:
 *   False when the steps ran out, so `pair` is not complete.
 */
function pairLines(
  a: Int32Array,
  b: Int32Array,
  from: number,
  to: number,
  pair: Int32Array,
  work: { left: number },
): boolean {
  const [head, tail] = equalEnds(a, b);
  for (let i = 0; i < head; i++) pair[from + i] = to + i;
  for (let i = 1; i <= tail; i++) pair[from + a.length - i] = to + b.length - i;
  const old = a.subarray(head, a.length - tail);
  const now = b.subarray(head, b.length - tail);
  if (!old.length || !now.length) return true;
  if (old.length === 1) {
    const j = now.indexOf(old[0]!);
    if (j >= 0) pair[from + head] = to + head + j;
    return true;
  }
  const mid = old.length >> 1;
  const top = old.subarray(0, mid);
  const bottom = old.slice(mid).reverse();
  const back = now.slice().reverse();
  const longer = now.length - old.length;
  const shorter = Math.min(old.length, now.length);
  // Lines move little in most edits, so look near first. A diff that misses
  // `missed` lines of the shorter text never moves a line farther than that,
  // so the result is exact when `reach` covers it.
  for (let reach = 32; ; ) {
    const [low, high] = [Math.min(0, longer) - reach, Math.max(0, longer) + reach];
    const above = commonCounts(top, now, low, high, work);
    const below = above && commonCounts(bottom, back, low, high, work);
    if (!above || !below) return false;
    let split = 0;
    let best = -1;
    for (let j = 0; j <= now.length; j++) {
      const common = above[j]! + below[now.length - j]!;
      if (common > best) [best, split] = [common, j];
    }
    const missed = shorter - best;
    if (missed > reach) {
      reach = Math.min(missed, reach * 8);
      continue;
    }
    if (best === 0) return true;
    return (
      pairLines(top, now.subarray(0, split), from + head, to + head, pair, work) &&
      pairLines(
        old.subarray(mid),
        now.subarray(split),
        from + head + mid,
        to + head + split,
        pair,
        work,
      )
    );
  }
}

/**
 * Pair only the lines that each text holds exactly once, as many as keep their
 * order. For texts that are too much work for `pairLines`: a repeated line has
 * no sure match there, so it gets none.
 *
 * Args:
 *   a: The old lines, as numbers.
 *   b: The new lines, as numbers.
 *   from: The index of the first line of both in their files.
 *   pair: Gets the new index of each old line that is kept.
 */
function pairUniqueLines(a: Int32Array, b: Int32Array, from: number, pair: Int32Array): void {
  const once = (lines: Int32Array) => {
    const at = new Map<number, number>();
    lines.forEach((line, i) => at.set(line, at.has(line) ? -1 : i));
    return at;
  };
  const inA = once(a);
  const inB = once(b);
  // The longest rising run of `b` indexes (patience sorting): `ends[n]` is the
  // old line that ends the best run of n + 1 lines so far.
  const ends: number[] = [];
  const target = new Int32Array(a.length);
  const before = new Int32Array(a.length).fill(-1);
  a.forEach((line, i) => {
    const j = inB.get(line) ?? -1;
    if (j < 0 || inA.get(line) !== i) return;
    target[i] = j;
    let low = 0;
    let high = ends.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (target[ends[mid]!]! < j) low = mid + 1;
      else high = mid;
    }
    if (low) before[i] = ends[low - 1]!;
    ends[low] = i;
  });
  for (let i = ends.at(-1) ?? -1; i >= 0; i = before[i]!) pair[from + i] = from + target[i]!;
}

/**
 * Move each added (or removed) block of lines to its clearest place.
 *
 * With repeated lines, a smallest diff can put a block in more than one place:
 * a new record above `{` is `{ new }`, or `new } {` one line lower. The rule: a
 * block starts at its least indented line that is not empty and does not only
 * close something; of equal places, the highest one. So a block that goes in
 * above a line pushes that line down.
 *
 * Args:
 *   lines: The lines of the text that holds the blocks.
 *   pair: The other text's index of each line, -1 for a line of a block. Changed in place.
 *   size: The line count of the other text.
 */
function placeBlocks(lines: readonly string[], pair: Int32Array, size: number): void {
  const depth = (line: string) => (/^\s*([\])}]|<\/|$)/.test(line) ? Infinity : line.search(/\S/));
  for (let i = 0; i < pair.length; i++) {
    if (pair[i] !== -1) continue;
    let start = i;
    while (i < pair.length && pair[i] === -1) i++;
    let end = i;
    // The line of the other text that follows the block.
    let next = end < pair.length ? pair[end]! : size;
    // Lines of the other text changed here too: the block replaces them and stays.
    if (start ? pair[start - 1] !== next - 1 : next) continue;
    const up = () => {
      pair[--end] = --next;
      pair[--start] = -1;
    };
    while (start && next && pair[start - 1] === next - 1 && lines[start - 1] === lines[end - 1])
      up();
    let best = start;
    while (end < pair.length && pair[end] === next && lines[start] === lines[end]) {
      pair[start++] = next++;
      pair[end++] = -1;
      if (depth(lines[start]!) < depth(lines[best]!)) best = start;
    }
    i = Math.max(i, end);
    while (start > best) up();
  }
}

/** Turn a pairing around: the old index of each of `size` new lines, -1 for none. */
function inverse(pair: Int32Array, size: number): Int32Array {
  const back = new Int32Array(size).fill(-1);
  pair.forEach((j, i) => {
    if (j >= 0) back[j] = i;
  });
  return back;
}

type LineMap = (line: number) => number | null;

// One map for each old text that has comments, for its file's text now. An
// edit of another file, or one more comment on the same text, finds it here.
const LINE_MAPS = 20;
const lineMaps = new Map<string, { to: string; map: LineMap }>();

/**
 * Map each line number of a file's old text to the same line in its new
 * text, so a comment stays on its line when lines above it move. The map keeps
 * as many lines as a smallest diff; `placeBlocks` has the rule for repeated lines.
 * When the changed part needs more than `MATCH_STEPS`, only its lines that
 * occur once in both texts are kept.
 *
 * Args:
 *   from: The file's old text.
 *   to: The file's new text.
 *
 * Returns:
 *   The new number of an old line, null when the new text does not have the
 *   line; the same function for the same two texts while it is cached.
 */
export function lineMap(from: string, to: string): LineMap {
  const hit = lineMaps.get(from);
  lineMaps.delete(from);
  const entry = hit?.to === to ? hit : { to, map: newLineMap(from, to) };
  lineMaps.set(from, entry);
  if (lineMaps.size > LINE_MAPS) lineMaps.delete(lineMaps.keys().next().value!);
  return entry.map;
}

/** Make the map that `lineMap` returns. */
function newLineMap(from: string, to: string): LineMap {
  const split = (text: string) => (body(text) ? body(text).split("\n") : []);
  const a = split(from);
  const b = split(to);
  // One key press changes one place, so nearly all lines end here.
  const [head, tail] = equalEnds(a, b);
  const pair = Int32Array.from(a, (_, i) =>
    i < head ? i : i >= a.length - tail ? i + b.length - a.length : -1,
  );
  // Equal lines get the same number, which compares faster than text.
  const ids = new Map<string, number>();
  const id = (line: string) => {
    const known = ids.get(line) ?? ids.size;
    if (known === ids.size) ids.set(line, known);
    return known;
  };
  const numbers = (lines: string[]) => Int32Array.from(lines.slice(head, lines.length - tail), id);
  const [old, now] = [numbers(a), numbers(b)];
  if (!pairLines(old, now, head, head, pair, { left: MATCH_STEPS })) {
    pair.fill(-1, head, a.length - tail);
    pairUniqueLines(old, now, head, pair);
  }
  const back = inverse(pair, b.length);
  placeBlocks(b, back, a.length);
  const placed = inverse(back, a.length);
  placeBlocks(a, placed, b.length);
  return (line) => {
    const at = placed[line - 1] ?? -1;
    return at < 0 ? null : at + 1;
  };
}

/**
 * Count the lines a file's change added and removed.
 *
 * Args:
 *   file: A draft file.
 *
 * Returns:
 *   The added and removed line counts.
 */
export function fileStats(file: DraftFile): { added: number; removed: number } {
  return !isChanged(file)
    ? { added: 0, removed: 0 }
    : countChanges(draftRows(file.before, file.after));
}

/** One file an agent turn changed: its text before the turn, and at the turn's end. */
export interface TurnChange {
  /** Null when the draft did not hold the file before the turn. */
  before: string | null;
  after: string;
}

/**
 * List the files one agent turn changed, with their texts before and after it.
 * The pane's "Last turn" source diffs these texts, so later user edits do not show.
 *
 * Args:
 *   start: The draft's texts when the turn started, by path.
 *   end: The draft's texts when the turn ended, or now while it runs.
 *
 * Returns:
 *   Each path the turn changed, mapped to its texts before and after the
 *   turn. A file the turn only dropped from the draft is left out: the draft
 *   no longer shows it.
 */
export function turnChanges(
  start: Readonly<Record<string, string>>,
  end: Readonly<Record<string, string>>,
): ReadonlyMap<string, TurnChange> {
  const changes = new Map<string, TurnChange>();
  for (const [path, after] of Object.entries(end)) {
    const before = Object.hasOwn(start, path) ? start[path]! : null;
    if (before === null || body(before) !== body(after)) changes.set(path, { before, after });
  }
  return changes;
}
