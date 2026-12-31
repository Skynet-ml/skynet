import { classHighlighter, highlightTree } from "@lezer/highlight";
import { parser as pythonParser } from "@lezer/python";

import { lineDiff } from "@/shared/lib/line-diff";

import { body, type TurnChange } from "../draft-changes";

/** One file the review pane shows: its repository text and the draft text. */
export interface RepoFile {
  path: string;
  before: string;
  after: string;
  /** The repository text is still on its way, so no diff is known yet. */
  loading?: boolean;
  /** The repository holds this file, so an empty `before` is an empty file, not a new one. */
  existed?: boolean;
  /** The repository could not give this file as text. */
  issue?: "binary" | "too_large" | "missing" | "unreadable";
}

export type FileStatus = "added" | "modified" | "unchanged";

/** How the draft changed a file. A final newline alone is no change. */
export function statusOf(file: RepoFile): FileStatus {
  const before = body(file.before);
  const after = body(file.after);
  if (before === after) return "unchanged";
  // A file still loading has an empty `before` that is not real, so it must not read as added.
  if (file.loading) return "modified";
  // The draft cannot delete a file: an emptied one stays as an empty file, so it reads as modified.
  return before === "" && !file.existed ? "added" : "modified";
}

/** What the pane diffs: the whole draft against the repository, or the agent's last turn. */
export type DiffSource = "draft" | "turn";

// Each file's view keeps its object while the file and its turn text stay the
// same, so the rows of a file do not redraw on every keystroke in another one.
const turnViews = new WeakMap<RepoFile, RepoFile>();

/**
 * Show only the agent's last turn: each file the turn changed diffs its text
 * before the turn against its text at the turn's end, and every other file
 * reads as unchanged. User edits made after the turn do not show.
 *
 * Args:
 *   files: The pane's files, diffed against the repository.
 *   turn: Each file the turn changed, with its texts before and after the
 *     turn. A null before means the draft did not hold the file yet, so its
 *     base is the repository's.
 *
 * Returns:
 *   The files with the turn's texts.
 */
export function turnView(
  files: readonly RepoFile[],
  turn: ReadonlyMap<string, TurnChange>,
): RepoFile[] {
  return files.map((file) => {
    const change = turn.get(file.path);
    const before = change ? (change.before ?? file.before) : file.after;
    const after = change ? change.after : file.after;
    // A file the draft held before the turn exists, so an empty text there is not a new file.
    const existed = change && change.before !== null ? true : file.existed;
    if (file.before === before && file.after === after && file.existed === existed) return file;
    const hit = turnViews.get(file);
    if (hit && hit.before === before && hit.after === after && hit.existed === existed) return hit;
    const view = { ...file, before, after, existed };
    turnViews.set(file, view);
    return view;
  });
}

/**
 * Pick the texts a file tab's editor holds. Under "Last turn", a file the turn
 * did not change keeps the draft's file: its base stays the repository text,
 * so the editor does not rebuild on each keystroke.
 *
 * Args:
 *   view: The file as the pane's source shows it.
 *   draft: The same file in the whole draft, if the draft holds it.
 *   turn: The last turn's changes while "Last turn" is the source, else null.
 *
 * Returns:
 *   The file whose texts the editor shows.
 */
export function editorFile(
  view: RepoFile,
  draft: RepoFile | undefined,
  turn: ReadonlyMap<string, TurnChange> | null | undefined,
): RepoFile {
  return turn && draft && !turn.has(view.path) ? draft : view;
}

export interface DiffLine {
  kind: "same" | "add" | "del";
  text: string;
  oldNo?: number;
  newNo?: number;
}

type DiffBlock = { kind: "lines"; lines: DiffLine[] } | { kind: "fold"; lines: DiffLine[] };

function split(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  return lines;
}

// The tree, the totals, the open diff and the editor's change marks all read
// the same diffs on each render and keystroke, so recent results stay. Keyed
// by the new text first: many new files share the empty old text. SKY-628.
const DIFF_CACHE_SIZE = 200;
const diffCache = new Map<string, Map<string, DiffLine[]>>();

/**
 * Diff two texts line by line, with line numbers on both sides.
 *
 * Args:
 *   before: The old text.
 *   after: The new text.
 *   ignoreSpace: Compare lines with all white space removed, as `git diff -w` does.
 *
 * Returns:
 *   Every line in order. Big files fall back to "all out, all in" through `lineDiff`'s cap.
 *   The same array for the same texts while it is cached, so callers must not change it.
 */
export function diffLines(before: string, after: string, ignoreSpace = false): DiffLine[] {
  const inner = `${ignoreSpace ? "w" : "-"}${before}`;
  const byAfter = diffCache.get(after);
  const hit = byAfter?.get(inner);
  if (byAfter) {
    // Move the entry to the end, so the oldest unused one leaves first.
    diffCache.delete(after);
    diffCache.set(after, byAfter);
  }
  if (hit) return hit;
  const out = computeDiff(before, after, ignoreSpace);
  const entry = byAfter ?? new Map<string, DiffLine[]>();
  if (entry.size >= 4) entry.delete(entry.keys().next().value!);
  entry.set(inner, out);
  diffCache.set(after, entry);
  while (diffCache.size > DIFF_CACHE_SIZE) diffCache.delete(diffCache.keys().next().value!);
  return out;
}

function computeDiff(before: string, after: string, ignoreSpace: boolean): DiffLine[] {
  const a = split(before);
  const b = split(after);
  // The "." mark keeps an empty line from reading as an empty text.
  const key = (s: string) => `.${ignoreSpace ? s.replace(/\s+/g, "") : s}`;
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  for (const step of lineDiff(a.map(key).join("\n"), b.map(key).join("\n"))) {
    if (step.type === "same") {
      out.push({ kind: "same", text: b[j]!, oldNo: i + 1, newNo: j + 1 });
      i++;
      j++;
    } else if (step.type === "add") {
      out.push({ kind: "add", text: b[j]!, newNo: j + 1 });
      j++;
    } else if (step.type === "del") {
      out.push({ kind: "del", text: a[i]!, oldNo: i + 1 });
      i++;
    }
  }
  return out;
}

/** Group a diff into changed regions with `context` lines, folding the rest. */
export function diffBlocks(lines: DiffLine[], context = 3): DiffBlock[] {
  const keep = lines.map(() => false);
  lines.forEach((line, n) => {
    if (line.kind === "same") return;
    for (let k = Math.max(0, n - context); k <= Math.min(lines.length - 1, n + context); k++)
      keep[k] = true;
  });
  const blocks: DiffBlock[] = [];
  lines.forEach((line, n) => {
    const kind = keep[n] ? "lines" : "fold";
    const last = blocks[blocks.length - 1];
    if (last && last.kind === kind) last.lines.push(line);
    else blocks.push({ kind, lines: [line] });
  });
  return blocks;
}

export function stats(file: RepoFile): { added: number; removed: number } {
  if (file.loading || file.issue) return { added: 0, removed: 0 };
  let added = 0;
  let removed = 0;
  for (const line of diffLines(file.before, file.after)) {
    if (line.kind === "add") added++;
    if (line.kind === "del") removed++;
  }
  return { added, removed };
}

interface Token {
  text: string;
  cls: string;
}

/** Highlight one line. Python files parse per line, so a multi-line string loses its colour. */
export function highlightLine(path: string, text: string): Token[] {
  if (!path.endsWith(".py") || text === "") return [{ text, cls: "" }];
  const tree = pythonParser.parse(text);
  const tokens: Token[] = [];
  let at = 0;
  highlightTree(tree, classHighlighter, (from, to, cls) => {
    if (from > at) tokens.push({ text: text.slice(at, from), cls: "" });
    tokens.push({ text: text.slice(from, to), cls });
    at = to;
  });
  if (at < text.length) tokens.push({ text: text.slice(at), cls: "" });
  return tokens;
}

export function baseName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

export function dirName(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

export interface TreeNode {
  name: string;
  path: string;
  children?: TreeNode[];
  file?: RepoFile;
}

/** `folders` are folders to show also when no file of them is known. */
export function buildTree(files: RepoFile[], folders: readonly string[] = []): TreeNode {
  const root: TreeNode = { name: "", path: "", children: [] };
  // A lookup per folder, so a large repository does not scan each folder's list.
  const byName = new Map<TreeNode, Map<string, TreeNode>>();
  const add = (whole: string, file?: RepoFile) => {
    const parts = whole.split("/");
    let node = root;
    parts.forEach((part, n) => {
      const path = parts.slice(0, n + 1).join("/");
      const leaf = file !== undefined && n === parts.length - 1;
      let names = byName.get(node);
      if (!names) byName.set(node, (names = new Map()));
      let child = names.get(part);
      if (!child) {
        child = leaf ? { name: part, path, file } : { name: part, path, children: [] };
        node.children!.push(child);
        names.set(part, child);
      }
      node = child;
    });
  };
  for (const file of files) add(file.path, file);
  for (const folder of folders) add(folder);
  const sort = (node: TreeNode) => {
    node.children?.sort((x, y) =>
      !!x.children === !!y.children ? x.name.localeCompare(y.name) : x.children ? -1 : 1,
    );
    node.children?.forEach(sort);
  };
  sort(root);
  return root;
}

/**
 * Score how well `query` matches `text` as an in-order subsequence, or 0 for no match.
 * Consecutive letters and letters at a word start score higher, close to Codex's matcher.
 */
export function fuzzyScore(query: string, text: string): number {
  const q = query.trim().toLowerCase();
  const t = text.toLowerCase();
  if (!q) return 0;
  let score = 0;
  let at = 0;
  let last = -2;
  for (const ch of q) {
    const i = t.indexOf(ch, at);
    if (i < 0) return 0;
    score += 1 + (i === last + 1 ? 2 : 0) + (i === 0 || /[/._\-\s]/.test(t[i - 1] ?? "") ? 2 : 0);
    last = i;
    at = i + 1;
  }
  return score;
}
