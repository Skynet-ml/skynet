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

/**
 * Count the lines that `a` and each start of `b` have in common, in order (the
 * longest common subsequence). One step handles 32 lines of `b`, so files of
 * many thousand lines stay fast (bit-parallel LCS, Hyyrö 2004).
 *
 * Args:
 *   a: The lines to look for.
 *   b: The lines whose starts are counted.
 *
 * Returns:
 *   At index j, the count for the first j lines of `b`.
 */
function commonCounts(a: readonly string[], b: readonly string[]): Int32Array {
  // Where each line is in `b`: pairs of a word's index and the line's bits in it.
  const places = new Map<string, number[]>();
  b.forEach((line, j) => {
    const at = places.get(line);
    const word = j >>> 5;
    const bit = (1 << (j & 31)) >>> 0;
    if (!at) places.set(line, [word, bit]);
    else if (at[at.length - 2] === word) at[at.length - 1]! += bit;
    else at.push(word, bit);
  });
  // A bit is 0 where the count goes up by one.
  const row = new Uint32Array((b.length + 31) >>> 5).fill(0xffffffff);
  for (const line of a) {
    const at = places.get(line);
    if (!at) continue;
    let carry = 0;
    // A word with no match and no carry does not change.
    for (let k = 0, w = at[0]!; w < row.length; w = carry ? w + 1 : (at[k] ?? row.length)) {
      const bits = at[k] === w ? at[k + 1]! : 0;
      if (bits) k += 2;
      const old = row[w]!;
      const sum = old + ((old & bits) >>> 0) + carry;
      row[w] = sum | (old & ~bits);
      carry = sum > 0xffffffff ? 1 : 0;
    }
  }
  const counts = new Int32Array(b.length + 1);
  for (let j = 0; j < b.length; j++) {
    counts[j + 1] = counts[j]! + (((row[j >>> 5]! >>> (j & 31)) & 1) ^ 1);
  }
  return counts;
}

// Enough to tell equal blocks apart; it bounds the cost in a file of one repeated line.
const MAX_CONTEXT = 50;

/**
 * Score how well the lines around line `i` of `a` match those around line `j`
 * of `b`. Equal lines on both sides score higher than as many on one side.
 */
function sameAround(a: readonly string[], b: readonly string[], i: number, j: number): number {
  const count = (step: number) => {
    let n = 1;
    while (n <= MAX_CONTEXT && i + n * step in a && a[i + n * step] === b[j + n * step]) n++;
    return n;
  };
  return count(-1) * count(1);
}

/**
 * Map each line number of a file's old text to the same line in its new
 * text, so a comment stays on its line when lines above it move. A line is
 * kept when a smallest diff of the two texts keeps it. When it could go to
 * more than one equal line, it goes to the one whose surroundings match best.
 *
 * Args:
 *   from: The file's old text.
 *   to: The file's new text.
 *
 * Returns:
 *   The new number of an old line; null when the new text does not have the line.
 */
export function lineMap(from: string, to: string): (line: number) => number | null {
  const split = (text: string) => (body(text) ? body(text).split("\n") : []);
  const a = split(from);
  const b = split(to);
  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  const most = Math.min(a.length, b.length) - head;
  while (tail < most && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  return (line) => {
    if (line <= head) return line;
    if (line > a.length) return null;
    if (line > a.length - tail) return line + b.length - a.length;
    const i = line - 1;
    const before = commonCounts(a.slice(0, i), b);
    const after = commonCounts(a.slice(i + 1).reverse(), [...b].reverse());
    // The most common lines when the line is dropped, then when it is kept.
    let best = 0;
    for (let j = 0; j <= b.length; j++) best = Math.max(best, before[j]! + after[b.length - j]!);
    let found: number | null = null;
    let around = 0;
    b.forEach((text, j) => {
      if (text !== a[i]) return;
      const common = before[j]! + 1 + after[b.length - 1 - j]!;
      if (common < best) return;
      const same = sameAround(a, b, i, j);
      if (common === best && same <= around) return;
      best = common;
      around = same;
      found = j + 1;
    });
    return found;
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
