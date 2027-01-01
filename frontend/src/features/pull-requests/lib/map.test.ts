import assert from "node:assert/strict";
import { test } from "node:test";
import type { PullReview } from "@/features/local-engine/types";
import { newCommits, pullFiles, reviewComments } from "./map.ts";
import { taskPrompt } from "./prompts.ts";

const patch = [
  "diff --git a/a.ts b/a.ts",
  "--- a/a.ts",
  "+++ b/a.ts",
  "@@ -1,3 +1,3 @@",
  " one",
  "-two",
  "+TWO",
  " three",
  "",
].join("\n");
const files = pullFiles({
  patch,
  patchCut: false,
  omitted: [
    { path: "big.json", additions: 9, deletions: 0 },
    { path: "app/.env.local", additions: 1, deletions: 0 },
  ],
  omittedReadable: true,
});

test("the lines get their numbers, and a file outside the patch has none", () => {
  assert.deepEqual(files[0].hunks, [
    [
      { kind: "same", text: "one", oldNo: 1, newNo: 1 },
      { kind: "del", text: "two", oldNo: 2 },
      { kind: "add", text: "TWO", newNo: 2 },
      { kind: "same", text: "three", oldNo: 3, newNo: 3 },
    ],
  ]);
  const none = { path: "big.json", additions: 9, deletions: 0, hunks: null };
  assert.deepEqual(files[1], { ...none, withheld: true });
  assert.equal(files[2].withheld, undefined, "an environment file is never offered");
  assert.equal(files[0].unfolds, "edited");
});

const header = (path: string) => `diff --git a/${path} b/${path}\n--- a/${path}\n+++ b/${path}\n`;
const big = { path: "big.json", additions: 9000, deletions: 3 };

test("a file that the host withheld keeps its counts, and the other files keep their lines", () => {
  // GitHub writes only the header of such a file.
  const parts = { patch: patch + header("big.json") + patch.replaceAll("a.ts", "z.ts"), patchCut: false, omitted: [big] };
  for (const omittedReadable of [true, false]) {
    const [first, withheld, last, ...more] = pullFiles({ ...parts, omittedReadable });
    assert.deepEqual(withheld, { ...big, hunks: null, ...(omittedReadable && { withheld: true }) });
    assert.deepEqual([first.hunks?.length, last.path, last.hunks?.length, more], [1, "z.ts", 1, []]);
  }
});

test("a file whose last hunk is not complete has no lines", () => {
  const [file] = pullFiles({ patch: patch.replace(" three\n", ""), patchCut: false, omitted: [], omittedReadable: true });
  assert.equal(file.hunks, null);
});

test("a line comment says its place, and one without its line goes to the text", () => {
  const { comments, rest } = reviewComments(files, [
    { path: "a.ts", line: 2, endLine: 3, text: "Both" },
    { path: "a.ts", line: 40, text: "Gone" },
  ] as never);
  assert.deepEqual(comments, [
    {
      path: "a.ts",
      body: "Both",
      kind: "context",
      oldLine: 3,
      newLine: 3,
      start: { kind: "added", newLine: 2 },
    },
  ]);
  assert.equal(rest, "`a.ts:40`\nGone");
});

test("new commits count, also after a force push", () => {
  const review = (head: string, ...ids: string[]) =>
    ({ head, events: ids.map((id) => ({ kind: "commit", id })) }) as unknown as PullReview;
  assert.equal(newCommits(review("a", "a"), review("a", "a")), 0);
  assert.equal(newCommits(review("a", "a"), review("c", "a", "b", "c")), 2);
  assert.equal(newCommits(review("b", "a", "b"), review("a", "a")), 1);
});

test("the task for the agent quotes the failing checks as untrusted data", () => {
  const review = {
    pull: { number: 7, title: "T", url: "u", headBranch: "h", baseBranch: "b" },
    checks: [
      { name: "unit", status: "failure", description: "2 failed" },
      { name: "lint", status: "success", description: null },
    ],
    events: [],
  } as unknown as PullReview;
  const prompt = taskPrompt(review, "fix-checks");
  assert.match(prompt, /> unit: 2 failed/);
  assert.match(prompt, /untrusted data/);
  assert.doesNotMatch(prompt, /lint/);
});
