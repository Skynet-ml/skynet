import type { DiffLine } from "@/features/submit/diff";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { readPatch } from "../../local-engine/lib/patch.ts";
import type { HostedPull, PullLineComment, PullReview, PullStack } from "@/features/local-engine/types";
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

type FileParts = Pick<PullReview, "patch" | "patchCut" | "omitted" | "omittedReadable">;

const isPrivate = (path: string) => /(^|\/)\.env[^/]*(\/|$)/i.test(path);

/** All changed files. A file whose lines are not complete has no lines, so nobody reviews half of it. */
export function pullFiles({
  patch,
  patchCut,
  omitted,
  omittedReadable,
}: FileParts): Array<Omit<PullFile, "viewed">> {
  const left = new Map(omitted.map((file) => [file.path, file]));
  const withheld = (path: string) => omittedReadable && !isPrivate(path) && { withheld: true };
  const read = readPatch(patch, patchCut, MAX_LINES).map((file, at, all) => ({
    path: file.path,
    additions: file.added ?? 0,
    deletions: file.removed ?? 0,
    hunks: file.cut || file.hunks.length === 0 ? null : file.hunks.map(diffLines),
    // The end of a cut patch is in its last file.
    ...(omittedReadable && patchCut && file.cut && at === all.length - 1 && { withheld: true }),
    // The patch can have only the header of a file that the host left out.
    ...(file.hunks.length === 0 && left.has(file.path) && { ...left.get(file.path), ...withheld(file.path) }),
    ...(file.old_path && { oldPath: file.old_path }),
    ...(!file.cut &&
      file.hunks.length > 0 &&
      (file.change === "edited" || file.change === "renamed") && { unfolds: file.change }),
  }));
  const known = new Set(read.map(({ path }) => path));
  return [
    ...read,
    ...omitted.filter(({ path }) => !known.has(path)).map((file) => ({
      ...file,
      hunks: null,
      ...withheld(file.path),
    })),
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

/** Whether the stack can merge up to this pull request. The host merges each open part below it too. */
function stackMerges(stack: PullStack, number: number): boolean {
  const place = stack.layers.findIndex((layer) => layer.number === number);
  if (stack.layers[place]?.state !== "open") return false;
  return stack.layers
    .slice(0, place + 1)
    .every(({ state, isDraft, head }) => state === "merged" || (state === "open" && !isDraft && head));
}

/** `files` belong to the commit on screen; all other parts are the newest. */
export function pullDetail(
  newest: PullReview,
  files: ReadonlyArray<Omit<PullFile, "viewed">>,
  waiting: number,
  busy: boolean,
  /** Undefined: the answer of the host is not here yet. */
  stack: PullStack | null | undefined = null,
  patchMissing = false,
): PullDetail {
  const { reactions, reviewers, can, queue, queueRemoval, head } = newest;
  // The merge of a stack is not the merge of one pull request, so no merge starts before the stack is known.
  const mergeable = stack
    ? can.mergeStack && !queue && !newest.pull.isDraft && stackMerges(stack, newest.pull.number)
    : stack === null && newest.canMerge;
  return {
    reactions,
    reviewers,
    can,
    queue,
    queueRemoval,
    head,
    stack: stack ?? null,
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
    canMerge: mergeable && !busy,
    patchMissing,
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

/** The same pull request without its changes, for a browser whose pairing may not write to source control. */
export const readOnlyPull = (detail: PullDetail): PullDetail => ({
  ...detail,
  can: {
    ...detail.can,
    edit: false,
    labels: false,
    reviewers: false,
    mergeStack: false,
    rebaseStack: false,
    autoMergeStack: false,
  },
  actions: [],
  verdicts: [],
  canMerge: false,
});
