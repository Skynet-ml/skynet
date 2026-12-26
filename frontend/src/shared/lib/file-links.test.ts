import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { baseName, isDriveHref, parseFileHref, resolveFileLink } from "./file-links.ts";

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

test("a Markdown link target with a drive letter is a file", () => {
  for (const [href, path, line] of [
    [String.raw`C:\Users\me\app\main.py`, String.raw`C:\Users\me\app\main.py`, null],
    [String.raw`C:\Users\me\app\main.py:12`, String.raw`C:\Users\me\app\main.py`, 12],
    ["C:/Users/me/app/main.py", "C:/Users/me/app/main.py", null],
    ["c:/Users/me/app/main.py#L7", "c:/Users/me/app/main.py", 7],
    [String.raw`C:\My Files\my app\main.py:3`, String.raw`C:\My Files\my app\main.py`, 3],
    [String.raw`C:\Users\דנה\תיקייה\קובץ.md:2`, String.raw`C:\Users\דנה\תיקייה\קובץ.md`, 2],
    // Markdown encodes a backslash, a space and a Hebrew letter in a link target.
    ["C:%5CMy%20Files%5C%D7%A7.md:4", String.raw`C:\My Files\ק.md`, 4],
  ] as const)
    assert.deepEqual(parseFileHref(href), { path, line }, href);
});

test("text with a colon that is not a drive path is not a file", () => {
  for (const href of [
    "a:b",
    "a:b.ts",
    "C:main.py",
    "https://x",
    "https://x/a.ts",
    "x://host/a.ts",
    "ab:/x/a.ts",
    String.raw`ab:\x\a.ts`,
    "file:///C:/Users/me/a.ts",
    "javascript:/a.ts",
    "C:/",
    String.raw`C:\Users\me`,
    String.raw`C:\Users\me\.env`,
  ])
    assert.equal(parseFileHref(href), null, href);
});

const windows = { folder: String.raw`C:\Users\me\my app`, has };

test("a path in a picked Windows folder is relative to it, with /", () => {
  const want = {
    path: "src/a.ts",
    inside: true,
    full: String.raw`C:\Users\me\my app\src\a.ts`,
  };
  for (const raw of [
    "src/a.ts",
    String.raw`src\a.ts`,
    String.raw`C:\Users\me\my app\src\a.ts`,
    String.raw`C:\\Users\\me\\my app\\src\\a.ts`,
    "C:/Users/me/my app/src/a.ts",
    // Windows ignores letter case in a path.
    String.raw`c:\users\ME\my app\src\a.ts`,
    String.raw`C:\Users\me\my app\docs\..\src\a.ts`,
    "~/my app/src/a.ts",
    String.raw`~\my app\src\a.ts`,
  ])
    assert.deepEqual(resolveFileLink(raw, windows), want, raw);
  assert.deepEqual(resolveFileLink("src/a.ts", { folder: "C:/Users/me/my app/", has }), {
    ...want,
    full: "C:/Users/me/my app/src/a.ts",
  });
  assert.deepEqual(resolveFileLink(String.raw`D:\src\a.ts`, { folder: "D:\\", has }), {
    ...want,
    full: String.raw`D:\src\a.ts`,
  });
  assert.deepEqual(
    resolveFileLink(String.raw`C:\Users\דנה\פרויקט\קובץ.md`, {
      folder: String.raw`C:\Users\דנה\פרויקט`,
      has,
    }),
    { path: "קובץ.md", inside: true, full: String.raw`C:\Users\דנה\פרויקט\קובץ.md` },
  );
});

test("a path outside a picked Windows folder is never inside", () => {
  for (const raw of [
    String.raw`..\b.ts`,
    String.raw`src\..\..\b.ts`,
    String.raw`C:\Users\me\my app-two\a.ts`,
    String.raw`C:\Users\me\my app\..\b.ts`,
    String.raw`D:\Users\me\my app\src\a.ts`,
    String.raw`C:\..\..\a.ts`,
    String.raw`\\server\share\a.ts`,
    "/etc/hosts.conf",
    "~/other/a.ts",
  ])
    assert.equal(resolveFileLink(raw, windows).inside, false, raw);
  const full = (raw: string) => resolveFileLink(raw, windows).full;
  assert.equal(full(String.raw`C:\Users\me\my app\..\b.ts`), String.raw`C:\Users\me\b.ts`);
  assert.equal(full(String.raw`\\server\share\a.ts`), String.raw`\\server\share\a.ts`);
  assert.equal(full("/etc/hosts.conf"), "/etc/hosts.conf");
});

test("a drive path is absolute for a Mac folder and a hosted repository", () => {
  const raw = String.raw`C:\Users\me\app\src\a.ts`;
  assert.deepEqual(resolveFileLink(raw, local), { path: raw, inside: false, full: raw });
  assert.deepEqual(resolveFileLink(raw, hosted), { path: "src/a.ts", inside: true, full: raw });
});

test("a backslash in a relative path stays part of the name off Windows", () => {
  for (const base of [local, hosted])
    assert.equal(resolveFileLink(String.raw`src\a.ts`, base).path, String.raw`src\a.ts`);
});

test("a file name is the part after the last / and, in a Windows path, the last backslash", () => {
  for (const [path, name] of [
    ["src/a.ts", "a.ts"],
    ["a.ts", "a.ts"],
    ["src/", ""],
    ["", ""],
    [String.raw`C:\My Files\main.py`, "main.py"],
    ["C:/Users/me/main.py", "main.py"],
    [String.raw`C:\Users\me/src\קובץ שלי.md`, "קובץ שלי.md"],
    [String.raw`\\server\share\a.ts`, "a.ts"],
    [String.raw`/Users/me/a\b.txt`, String.raw`a\b.txt`],
  ] as const)
    assert.equal(baseName(path), name, path);
});

test("isDriveHref knows a drive path from a web address", () => {
  for (const href of ["C:/app/a.ts", String.raw`c:\app\a.ts`, "C:%5Capp%5Ca.ts"])
    assert.equal(isDriveHref(href), true, href);
  for (const href of ["x://host/a.ts", "C:main.py", "file:///C:/a.ts", "/C:/a.ts"])
    assert.equal(isDriveHref(href), false, href);
});
