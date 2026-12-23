import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseFileHref, resolveFileLink } from "./file-links.ts";

const known = new Set(["src/a.ts", "docs/plan.md", "docs/img/x.png", "README.md"]);
const has = (path: string) => known.has(path);
const local = { folder: "/Users/dana/app/", has };
const hosted = { folder: null, has };

test("a path in the picked folder is relative to it", () => {
  const want = { path: "src/a.ts", inside: true, full: "/Users/dana/app/src/a.ts" };
  for (const raw of [
    "src/a.ts",
    "./src/a.ts",
    "/Users/dana/app/src/a.ts",
    "~/app/src/a.ts",
    "src/x/../a.ts",
  ])
    assert.deepEqual(resolveFileLink(raw, local), want, raw);
});

test("a path outside the picked folder is never inside", () => {
  for (const raw of [
    "../b.ts",
    "src/../../b.ts",
    "/etc/hosts.conf",
    "/Users/dana/app-two/a.ts",
    "~/other/a.ts",
    "/Users/dana/app/../b.ts",
  ])
    assert.equal(resolveFileLink(raw, local).inside, false, raw);
  assert.equal(resolveFileLink("/Users/dana/app/../b.ts", local).full, "/Users/dana/b.ts");
});

test("a hosted agent's absolute path finds the repository file by its tail", () => {
  assert.deepEqual(resolveFileLink("/workspace/repo/src/a.ts", hosted), {
    path: "src/a.ts",
    inside: true,
    full: "/workspace/repo/src/a.ts",
  });
  assert.equal(resolveFileLink("/etc/hosts.conf", hosted).inside, false);
  assert.deepEqual(resolveFileLink("src/new.ts", hosted), {
    path: "src/new.ts",
    inside: true,
    full: null,
  });
});

test("a link in a rendered file starts at that file's folder, then at the root", () => {
  assert.equal(resolveFileLink("img/x.png", { ...hosted, from: "docs" }).path, "docs/img/x.png");
  assert.equal(resolveFileLink("../src/a.ts", { ...hosted, from: "docs" }).path, "src/a.ts");
  assert.equal(resolveFileLink("src/a.ts", { ...hosted, from: "docs" }).path, "src/a.ts");
  assert.equal(resolveFileLink("../../a.ts", { ...hosted, from: "docs" }).inside, false);
});

test("a Markdown link target is a file only when it is a path", () => {
  assert.deepEqual(parseFileHref("src/a.ts"), { path: "src/a.ts", line: null });
  assert.deepEqual(parseFileHref("src/a.ts:12"), { path: "src/a.ts", line: 12 });
  assert.deepEqual(parseFileHref("src/a.ts#L7"), { path: "src/a.ts", line: 7 });
  for (const href of ["src/a.ts#L7C5", "src/a.ts#L7C5-L9C3", "src/a.ts#L7-L9", "src/a.ts#L7C5-9"])
    assert.deepEqual(parseFileHref(href), { path: "src/a.ts", line: 7 }, href);
  assert.deepEqual(parseFileHref("docs/plan.md#goals"), { path: "docs/plan.md", line: null });
  assert.deepEqual(parseFileHref("my%20notes.md"), { path: "my notes.md", line: null });
  for (const href of [
    "https://a.co/x.ts",
    "mailto:a@b.co",
    "#top",
    "//a.co/x.ts",
    "/settings",
    "",
    "%E0%A4%A",
  ])
    assert.equal(parseFileHref(href), null, href);
});

test("an encoded # or ? belongs to the file name, not to an anchor or a query", () => {
  for (const [href, path, line] of [
    ["docs/C%23.md", "docs/C#.md", null],
    ["docs/C%23.md:3", "docs/C#.md", 3],
    ["docs/C%23.md#L2", "docs/C#.md", 2],
    ["a.md%23x.md", "a.md#x.md", null],
    ["a.md%23L2.md:5", "a.md#L2.md", 5],
    ["src/a.ts%3Fb.ts", "src/a.ts?b.ts", null],
    ["src/a%3F.ts:4-9", "src/a?.ts", 4],
    ["src/50%25.md:4", "src/50%.md", 4],
    // Only one decode: the name itself holds "%23".
    ["src/a%2523.md", "src/a%23.md", null],
    ["%D7%A7%D7%95%D7%91%D7%A5%23.md:2", "קובץ#.md", 2],
    ["תיקייה/קובץ.md#L5", "תיקייה/קובץ.md", 5],
    ["docs/plan.md:3#100%", "docs/plan.md", 3],
  ] as const)
    assert.deepEqual(parseFileHref(href), { path, line }, href);
  for (const href of ["src/a.ts?raw=1", "src/50%offer.md", "src/%E0%A4%A.md:2"])
    assert.equal(parseFileHref(href), null, href);
});
