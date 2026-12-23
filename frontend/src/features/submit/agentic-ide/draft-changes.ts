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

// The search for equal lines costs at most this many steps for each line, so
// it stays fast in a file of any size.
const MAX_EDITS = 1000;

/** Old lines from the first number up to the second, new lines from the third up to the fourth. */
type Span = readonly [aStart: number, aEnd: number, bStart: number, bEnd: number];

/**
 * Pair the equal lines of two texts, in order. Few edits get the smallest
 * diff. Past `MAX_EDITS` the lines that occur once in both texts split the
 * span, and each part is paired alone.
 */
function pairLines(
  a: readonly string[],
  b: readonly string[],
  [aStart, aEnd, bStart, bEnd]: Span,
  pair: (i: number, j: number) => void,
  split = true,
): void {
  while (aStart < aEnd && bStart < bEnd && a[aStart] === b[bStart]) pair(aStart++, bStart++);
  while (aStart < aEnd && bStart < bEnd && a[aEnd - 1] === b[bEnd - 1]) pair(--aEnd, --bEnd);
  if (aStart === aEnd || bStart === bEnd) return;
  const span: Span = [aStart, aEnd, bStart, bEnd];
  if (pairByEdits(a, b, span, pair) || !split) return;
  let [i, j] = [aStart, bStart];
  for (const [x, y] of [...uniquePairs(a, b, span), [aEnd, bEnd] as const]) {
    pairLines(a, b, [i, x, j, y], pair, false);
    if (x < aEnd) pair(x, y);
    [i, j] = [x + 1, y + 1];
  }
}

/** Pair the lines of the smallest diff (Myers); false, with no pair, past `MAX_EDITS`. */
function pairByEdits(
  a: readonly string[],
  b: readonly string[],
  [aStart, aEnd, bStart, bEnd]: Span,
  pair: (i: number, j: number) => void,
): boolean {
  const n = aEnd - aStart;
  const m = bEnd - bStart;
  const max = Math.min(MAX_EDITS, n + m);
  // The furthest old line on each diagonal (old minus new), and its state before each edit.
  const far = new Int32Array(2 * max + 3);
  const mid = max + 1;
  const steps: Int32Array[] = [];
  const fromAdd = (row: Int32Array, zero: number, k: number, d: number) =>
    k === -d || (k !== d && row[zero + k - 1]! < row[zero + k + 1]!);
  for (let d = 0; d <= max; d++) {
    steps.push(far.slice(mid - d - 1, mid + d + 2));
    for (let k = -d; k <= d; k += 2) {
      let x = fromAdd(far, mid, k, d) ? far[mid + k + 1]! : far[mid + k - 1]! + 1;
      while (x < n && x - k < m && a[aStart + x] === b[bStart + x - k]) x++;
      far[mid + k] = x;
      if (x < n || x - k < m) continue;
      let diagonal = k;
      for (let e = d; e >= 0; e--) {
        const row = steps[e]!;
        const add = fromAdd(row, e + 1, diagonal, e);
        const start = add ? row[e + 1 + diagonal + 1]! : row[e + 1 + diagonal - 1]! + 1;
        while (x > start) {
          x--;
          pair(aStart + x, bStart + x - diagonal);
        }
        x = add ? start : start - 1;
        diagonal += add ? 1 : -1;
      }
      return true;
    }
  }
  return false;
}

/** The longest run, in order in both texts, of lines that occur once in each. */
function uniquePairs(
  a: readonly string[],
  b: readonly string[],
  [aStart, aEnd, bStart, bEnd]: Span,
): Array<readonly [number, number]> {
  const once = (lines: readonly string[], start: number, end: number) => {
    const found = new Map<string, number>();
    for (let i = start; i < end; i++) found.set(lines[i]!, found.has(lines[i]!) ? -1 : i);
    return found;
  };
  const inNew = once(b, bStart, bEnd);
  type Link = { i: number; j: number; prev: Link | undefined };
  // The run of each length that ends at the lowest new line.
  const ends: Link[] = [];
  for (const [text, i] of once(a, aStart, aEnd)) {
    const j = inNew.get(text) ?? -1;
    if (i < 0 || j < 0) continue;
    let low = 0;
    let high = ends.length;
    while (low < high) {
      const half = (low + high) >> 1;
      if (ends[half]!.j < j) low = half + 1;
      else high = half;
    }
    ends[low] = { i, j, prev: ends[low - 1] };
  }
  const run: Array<readonly [number, number]> = [];
  for (let link = ends.at(-1); link; link = link.prev) run.push([link.i, link.j]);
  return run.reverse();
}

/**
 * Map each line number of a file's old text to the same line in its new
 * text, so a comment stays on its line when lines above it move.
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
  const at: number[] = [];
  pairLines(a, b, [0, a.length, 0, b.length], (i, j) => {
    at[i + 1] = j + 1;
  });
  return (line) => at[line] ?? null;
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
