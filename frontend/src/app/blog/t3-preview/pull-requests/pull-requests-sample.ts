import type { DiffLine } from "@/features/submit";
import type { PullDetail, PullSummary } from "@/features/pull-requests";
import type samples from "./pull-requests-sample.json";

export type Words = typeof samples.en;

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const STORE: DiffLine[][] = [
  [
    {
      kind: "same",
      text: 'import { readFile, writeFile } from "node:fs/promises";',
      oldNo: 1,
      newNo: 1,
    },
    { kind: "same", text: "", oldNo: 2, newNo: 2 },
    { kind: "del", text: "export function loadSession() {", oldNo: 3 },
    { kind: "del", text: "  return emptySession();", oldNo: 4 },
    { kind: "add", text: "export async function loadSession(file: string) {", newNo: 3 },
    { kind: "add", text: '  const saved = await readFile(file, "utf8");', newNo: 4 },
    { kind: "add", text: "  return JSON.parse(saved) as Session;", newNo: 5 },
    { kind: "same", text: "}", oldNo: 5, newNo: 6 },
  ],
  [
    { kind: "same", text: "export async function saveSession(s: Session) {", oldNo: 18, newNo: 19 },
    { kind: "add", text: "  await writeFile(sessionFile, JSON.stringify(s));", newNo: 20 },
    { kind: "same", text: "}", oldNo: 19, newNo: 21 },
  ],
];
const START: DiffLine[][] = [
  [
    { kind: "same", text: "async function start() {", oldNo: 8, newNo: 8 },
    { kind: "del", text: "  const session = loadSession();", oldNo: 9 },
    { kind: "add", text: "  const session = await loadSession(sessionFile);", newNo: 9 },
    { kind: "same", text: "  openWindow(session);", oldNo: 10, newNo: 10 },
    { kind: "same", text: "}", oldNo: 11, newNo: 11 },
  ],
];

export function samplePulls(words: Words, now: number, long: boolean): PullSummary[] {
  const at = (ms: number) => new Date(now - ms).toISOString();
  const make = (
    i: number,
    repository: string,
    number: number,
    author: string,
    headBranch: string,
    age: number,
    more: Partial<PullSummary>,
  ): PullSummary => ({
    id: `${repository}#${number}`,
    repository,
    number,
    title: long && i === 0 ? words.long : (words.titles[i] ?? ""),
    url: "https://example.com",
    author,
    state: "open",
    isDraft: false,
    headBranch: long && i === 0 ? `${headBranch}-with-tabs-drafts-and-scroll-position` : headBranch,
    baseBranch: "main",
    additions: 0,
    deletions: 0,
    updatedAt: at(age),
    mine: author === "you",
    reviewRequested: false,
    review: "none",
    checks: "passing",
    mergeability: "mergeable",
    ...more,
  });
  return [
    make(0, "acme/desktop", 214, "you", "fix/keep-session", 12 * MINUTE, {
      additions: 5,
      deletions: 3,
      review: "changes-requested",
      checks: "failing",
    }),
    make(1, "acme/desktop", 211, "dev-one", "feat/run-cost", 50 * MINUTE, {
      additions: 128,
      deletions: 14,
      reviewRequested: true,
      review: "review-required",
    }),
    make(2, "acme/server", 98, "dev-two", "fix/late-answers", 3 * HOUR, {
      additions: 42,
      deletions: 37,
      reviewRequested: true,
      review: "review-required",
      checks: "pending",
    }),
    make(3, "acme/server", 95, "you", "refactor/model-list", 26 * HOUR, {
      additions: 310,
      deletions: 296,
      review: "approved",
    }),
    make(4, "acme/desktop", 207, "you", "feat/file-search", 50 * HOUR, {
      additions: 77,
      deletions: 6,
      isDraft: true,
      checks: "pending",
      mergeability: "conflicting",
    }),
    make(5, "acme/server", 90, "dev-one", "chore/old-export", 120 * HOUR, {
      deletions: 184,
      review: "approved",
      state: "merged",
    }),
  ];
}

/** Each pull request gets the same talk and code; its checks and rights follow its row. */
export function sampleDetail(words: Words, pull: PullSummary, now: number): PullDetail {
  const at = (hours: number) => new Date(now - hours * HOUR).toISOString();
  const open = pull.state === "open";
  const status = (
    { failing: "failure", pending: "pending", passing: "success", none: "skipped" } as const
  )[pull.checks];
  const other = pull.mine ? "dev-one" : pull.author;
  return {
    body: words.body,
    checks: words.checks.map((name, i) => ({
      name,
      status:
        i === 0
          ? status === "pending"
            ? "success"
            : status
          : i === 3 && status === "pending"
            ? "pending"
            : "success",
      description:
        i === 0 && status !== "failure"
          ? (words.checkNotes[1] ?? null)
          : i === 3 && status !== "pending"
            ? (words.checkNotes[2] ?? null)
            : (words.checkNotes[i] ?? null),
      url: "https://example.com",
    })),
    events: [
      {
        kind: "commit",
        id: "c1",
        author: pull.author,
        title: words.commits[0] ?? "",
        createdAt: at(30),
      },
      {
        kind: "commit",
        id: "c2",
        author: pull.author,
        title: words.commits[1] ?? "",
        createdAt: at(29),
      },
      { kind: "comment", id: "m1", author: "dev-two", body: words.comment, createdAt: at(20) },
      { kind: "comment", id: "m2", author: pull.author, body: words.answer, createdAt: at(19) },
      ...(pull.review === "changes-requested"
        ? [
            {
              kind: "review" as const,
              id: "r1",
              author: other,
              verdict: "request-changes" as const,
              body: words.review,
              createdAt: at(4),
            },
          ]
        : []),
      {
        kind: "thread",
        id: "t1",
        path: "src/session/store.ts",
        line: 5,
        resolved: false,
        createdAt: at(4),
        comments: [
          { id: "t1a", author: other, body: words.thread, createdAt: at(4) },
          { id: "t1b", author: "you", body: words.threadAnswer, createdAt: at(1) },
        ],
      },
      {
        kind: "thread",
        id: "t2",
        path: "src/main/start.ts",
        line: 9,
        resolved: true,
        createdAt: at(3),
        comments: [{ id: "t2a", author: other, body: words.resolved, createdAt: at(3) }],
      },
    ],
    files: [
      { path: "src/session/store.ts", additions: 4, deletions: 2, viewed: "no", hunks: STORE },
      { path: "src/main/start.ts", additions: 1, deletions: 1, viewed: "changed", hunks: START },
      { path: "assets/session-icon.png", additions: 0, deletions: 0, viewed: "no", hunks: null },
    ],
    behindBy: pull.number === 214 ? 3 : 0,
    autoMerge: false,
    newCommits: pull.number === 211 ? 2 : 0,
    mergeMethods: ["squash", "merge", "rebase"],
    actions: open
      ? [pull.isDraft ? "ready" : "draft", "update-branch", "enable-auto-merge", "close"]
      : ["revert", "delete-branch"],
    verdicts: pull.mine ? ["comment"] : ["approve", "comment", "request-changes"],
    canMerge: open,
  };
}
