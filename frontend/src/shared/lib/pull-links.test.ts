import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";

import * as links from "./pull-links.ts";

const { linkedCommit, linkedLines, linkedPath, linkedRemark, pullBase, pullCommit, pullReference, pullTarget } = (
  "default" in links ? links.default : links
) as typeof links;

const SHA = "a".repeat(40);
const GITHUB = "https://github.com/acme/shop/pull/7";
const GITLAB = "https://gitlab.com/acme/team/shop/-/merge_requests/7";
const hash = (kind: string, path: string) => createHash(kind).update(path).digest("hex");

void test("the pull request of a link is its address with no tab, query or anchor", () => {
  assert.equal(pullBase(`${GITHUB}/files?w=1#diff-a`), GITHUB);
  assert.equal(pullBase(`${GITLAB}/diffs?commit_id=${SHA}`), GITLAB);
  assert.equal(
    pullBase("https://codeberg.org/a/b/pulls/3/files"),
    "https://codeberg.org/a/b/pulls/3",
  );
  assert.equal(
    pullBase("https://bitbucket.org/a/b/pull-requests/3/diff"),
    "https://bitbucket.org/a/b/pull-requests/3",
  );
  for (const other of [
    "https://github.com/acme/shop/pulls",
    "https://github.com/acme/shop/pull/7x",
    "javascript:alert(1)",
    "no",
  ])
    assert.equal(pullBase(other), null, other);
});

void test("a link, a number and a checkout command name a pull request", () => {
  for (const [text, reference] of [
    [` ${GITHUB}/files `, GITHUB],
    ["42", "42"],
    ["#42", "42"],
    ["gh pr checkout 42", "42"],
    [`gh co "${GITHUB}"`, GITHUB],
    [`glab mr checkout ${GITLAB}`, GITLAB],
    ["tea pr checkout 3", "3"],
    ["az repos pr checkout --id 9", "9"],
    ["0", null],
    ["main", null],
    ["gh pr view 42", null],
    ["", null],
  ] as const)
    assert.equal(pullReference(text), reference, text);
});

void test("a tab in the address opens that tab", () => {
  const kind = (link: string, artifacts?: boolean) => pullTarget(link, artifacts)?.kind ?? null;
  assert.equal(kind(GITHUB), null);
  assert.equal(kind(`${GITHUB}/files`), "code");
  assert.equal(kind(`${GITHUB}/changes`), "code");
  assert.equal(kind(`${GITHUB}/commits`), "commits");
  assert.equal(kind(`${GITHUB}/commits/${SHA}`), "code");
  assert.equal(kind(`${GITHUB}/commits/abc123`), null);
  assert.equal(kind(`${GITHUB}/checks`), "checks");
  assert.equal(kind(`${GITLAB}/pipelines`), "checks");
  assert.equal(kind(`${GITHUB}/artifacts`), "artifacts");
  assert.equal(kind(`${GITHUB}/artifacts`, false), null);
  const azure = "https://dev.azure.com/o/p/_git/r/pullrequest/4";
  assert.equal(kind(`${azure}?_a=files`), "code");
  assert.equal(kind(`${azure}?_a=commits`), null);
});

void test("an anchor names a comment, a heading, or lines of a file", () => {
  const timeline = (anchor: string) => ({ kind: "timeline", anchor });
  assert.deepEqual(pullTarget(`${GITHUB}#issuecomment-5`), timeline("issuecomment-5"));
  assert.deepEqual(pullTarget(`${GITHUB}/files#r9`), timeline("discussion_r9"));
  assert.deepEqual(pullTarget(`${GITHUB}#discussion-diff-9R3-R5`), timeline("discussion_r9"));
  assert.deepEqual(pullTarget(`${GITLAB}#note_4`), timeline("note_4"));
  assert.deepEqual(pullTarget(`${GITHUB}#note_4`), { kind: "summary", anchor: "note_4" });
  assert.deepEqual(pullTarget(`${GITHUB}#diff-a`), { kind: "summary", anchor: "diff-a" });

  const digest = hash("sha256", "src/a.ts");
  assert.deepEqual(pullTarget(`${GITHUB}/files#diff-${digest}`), {
    kind: "diff",
    digest,
    range: null,
  });
  assert.deepEqual(pullTarget(`${GITHUB}/files#diff-${digest}L3-R5`), {
    kind: "diff",
    digest,
    range: { start: 3, side: "left", end: 5, endSide: "right" },
  });
  assert.deepEqual(pullTarget(`${GITHUB}/files#diff-${digest}R0`), { kind: "code" });

  const old = hash("sha1", "src/a.ts");
  const range = (link: string) => {
    const found = pullTarget(link);
    return found?.kind === "diff" ? found.range : null;
  };
  assert.deepEqual(range(`${GITLAB}/diffs#${old}_3_5`), {
    start: 5,
    side: "right",
    end: 5,
    endSide: "right",
    oldLine: 3,
  });
  assert.deepEqual(range(`${GITLAB}/diffs#${old}_3_0`), {
    start: 3,
    side: "left",
    end: 3,
    endSide: "left",
  });
  assert.deepEqual(range(`${GITLAB}/diffs#line_${old.slice(0, 9)}_A8`), {
    start: 8,
    side: "right",
    end: 8,
    endSide: "right",
  });
  assert.deepEqual(pullTarget(`${GITLAB}/diffs?file=${old}`), {
    kind: "diff",
    digest: old,
    range: null,
  });
});

void test("only a complete commit id names a commit", () => {
  assert.equal(linkedCommit(`https://github.com/acme/shop/commit/${SHA.toUpperCase()}`), SHA);
  assert.equal(linkedCommit(`${GITHUB}/commits/${SHA}`), SHA);
  assert.equal(linkedCommit(`https://gitlab.com/a/b/c/-/commit/${SHA}`), SHA);
  assert.equal(linkedCommit(`https://bitbucket.org/a/b/commits/${SHA}`), SHA);
  assert.equal(linkedCommit("https://github.com/acme/shop/commit/abc1234"), null);
  assert.equal(linkedCommit(GITHUB), null);
  assert.equal(pullCommit(`${GITHUB}/changes/${SHA}`), SHA);
  assert.equal(pullCommit(`${GITLAB}/diffs?commit_id=${SHA}`), SHA);
  assert.equal(pullCommit(`https://github.com/acme/shop/commit/${SHA}`), null);
});

void test("each kind of digest finds its file", async () => {
  const paths = ["README.md", "src/דף.ts", `${"long/".repeat(30)}a.ts`];
  for (const path of paths)
    for (const digest of [
      hash("sha256", path),
      hash("sha1", path),
      hash("sha1", path).slice(0, 9),
      hash("md5", path),
    ])
      assert.equal(await linkedPath(digest, paths), path);
  assert.equal(await linkedPath("0".repeat(64), paths), null);
});

void test("a review with no text is its first line comment", () => {
  const at = (id: string, createdAt: string, n: number, review: number) => ({
    id,
    createdAt,
    url: `${GITHUB}#discussion_r${n}`,
    reviewUrl: `${GITHUB}#pullrequestreview-${review}`,
  });
  const lines = [
    at("late", "2026-01-02T00:00:00Z", 2, 8),
    at("first", "2026-01-01T00:00:00Z", 1, 8),
  ];
  const review = {
    id: "own",
    createdAt: "2026-01-01T00:00:00Z",
    url: `${GITHUB}#pullrequestreview-9`,
  };
  assert.equal(linkedRemark("pullrequestreview-8", [review], lines), "first");
  assert.equal(linkedRemark("pullrequestreview-9", [review], lines), "own");
  assert.equal(linkedRemark("discussion_r2", [review], lines), "late");
  assert.equal(linkedRemark("issuecomment-1", [review, { ...review, url: null }], lines), null);
});

void test("the linked lines can cross from the old side to the new one", () => {
  const same = { kind: "same" as const, oldNo: 1, newNo: 1 };
  const del = { kind: "del" as const, oldNo: 2 };
  const add = { kind: "add" as const, newNo: 2 };
  const last = { kind: "same" as const, oldNo: 3, newNo: 3 };
  const all = [same, del, add, last];
  const lines = (start: number, side: "left" | "right", end = start, endSide = side, more = {}) => [
    ...linkedLines(all, { start, side, end, endSide, ...more }),
  ];
  assert.deepEqual(lines(2, "left", 2, "right"), [del, add]);
  assert.deepEqual(lines(2, "right"), [add]);
  assert.deepEqual(lines(3, "right", 3, "right", { oldLine: 2 }), [del]);
  assert.deepEqual(lines(3, "right", 3, "right", { oldLine: 1 }), [last]);
  assert.deepEqual(lines(40, "right"), []);
});
