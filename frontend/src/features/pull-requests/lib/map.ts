import type { DiffLine } from "@/features/submit/diff";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { readPatch } from "../../local-engine/lib/patch.ts";
import type { HostedPull, PullLineComment, PullReview } from "@/features/local-engine/types";
import type { DraftComment, PullDetail, PullFile, PullSummary } from "../types";

/** The screen folds the files, so one file can have more lines than in the changes pane. */
const MAX_LINES = 5_000;

/** A pull request of the list. The address of its project stays in it. */
export type ListedPull = PullSummary & HostedPull;

export const listed = (pull: HostedPull): ListedPull => ({ ...pull, id: pull.url });

function diffLines(hunk: { old_start: number; new_start: number; lines: string[] }): DiffLine[] {
  let oldNo = hunk.old_start;
  let newNo = hunk.new_start;
  return hunk.lines.map((line) => {
    const text = line.slice(1);
    if (line.startsWith("+")) return { kind: "add", text, newNo: newNo++ };
    if (line.startsWith("-")) return { kind: "del", text, oldNo: oldNo++ };
    return { kind: "same", text, oldNo: oldNo++, newNo: newNo++ };
  });
}

type FileParts = Pick<PullReview, "patch" | "patchCut" | "omitted">;

/** All changed files. A file whose lines are not complete has no lines, so nobody reviews half of it. */
export function pullFiles({ patch, patchCut, omitted }: FileParts): Array<Omit<PullFile, "viewed">> {
  const read = readPatch(patch, patchCut, MAX_LINES).map((file) => ({
    path: file.path,
    additions: file.added ?? 0,
    deletions: file.removed ?? 0,
    hunks: file.cut || file.hunks.length === 0 ? null : file.hunks.map(diffLines),
  }));
  const known = new Set(read.map(({ path }) => path));
  return [
    ...read,
    ...omitted.filter(({ path }) => !known.has(path)).map((file) => ({ ...file, hunks: null })),
  ];
}

const commits = (review: PullReview) =>
  review.events.filter((event) => event.kind === "commit").map(({ id }) => id);

/** How many commits the screen does not show yet. */
export function newCommits(shown: PullReview, newest: PullReview): number {
  if (shown.head === newest.head) return 0;
  const known = new Set(commits(shown));
  // A force push can replace commits, so the count of new ones can be zero.
  return Math.max(1, commits(newest).filter((id) => !known.has(id)).length);
}

/** `files` belong to the commit on screen; all other parts are the newest. */
export function pullDetail(
  newest: PullReview,
  files: ReadonlyArray<Omit<PullFile, "viewed">>,
  waiting: number,
  busy: boolean,
): PullDetail {
  return {
    body: newest.body,
    checks: [...newest.checks],
    events: newest.events.map((event) =>
      event.kind === "thread" ? { ...event, comments: [...event.comments] } : event,
    ),
    files: files.map((file) => ({ ...file, viewed: newest.viewed[file.path] ?? "no" })),
    behindBy: newest.behindBy,
    autoMerge: newest.autoMerge,
    newCommits: waiting,
    mergeMethods: [...newest.mergeMethods],
    actions: busy ? [] : [...newest.actions],
    verdicts: [...newest.verdicts],
    canMerge: newest.canMerge && !busy,
  };
}

function place(files: ReadonlyArray<Omit<PullFile, "viewed">>, path: string, line: number) {
  const at = files
    .find((file) => file.path === path)
    ?.hunks?.flat()
    .find(({ newNo }) => newNo === line);
  if (!at) return null;
  return at.kind === "add"
    ? { kind: "added" as const, newLine: line }
    : { kind: "context" as const, oldLine: at.oldNo, newLine: line };
}

/** The line comments for the host, and the words whose lines are no longer in the change. */
export function reviewComments(
  files: ReadonlyArray<Omit<PullFile, "viewed">>,
  drafts: readonly DraftComment[],
): { comments: PullLineComment[]; rest: string } {
  const comments: PullLineComment[] = [];
  const rest: string[] = [];
  for (const { path, line, endLine = line, text } of drafts) {
    const start = place(files, path, line);
    const end = place(files, path, endLine);
    if (!start || !end) rest.push(`\`${path}:${line}\`\n${text}`);
    else comments.push({ path, body: text, ...end, ...(endLine !== line && { start }) });
  }
  return { comments, rest: rest.join("\n\n") };
}
