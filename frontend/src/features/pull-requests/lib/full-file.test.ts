import assert from "node:assert/strict";
import { test } from "node:test";
import { fullFile } from "./full-file.ts";
import { pullFiles } from "./map.ts";

const hunksOf = (...lines: string[]) =>
  pullFiles({
    patch: ["diff --git a/a b/a", "--- a/a", "+++ b/a", ...lines, ""].join("\n"),
    patchCut: false,
    omitted: [],
    omittedReadable: false,
  })[0].hunks!;
const text = (...lines: string[]) => `${lines.join("\n")}\n`;
const hunks = hunksOf("@@ -2,2 +2,3 @@", " b", "-c", "+C", "+D", "@@ -6 +7 @@", "-f", "+F");
const before = text("a", "b", "c", "d", "e", "f", "g");
const after = text("a", "b", "C", "D", "d", "e", "F", "g");

test("the unchanged lines come before, between and after the hunks", () => {
  const lines = fullFile(hunks, { before, after })!;
  assert.equal(
    lines.map(({ kind, text: line }) => `${{ same: " ", add: "+", del: "-" }[kind]}${line}`).join("|"),
    " a| b|-c|+C|+D| d| e|-f|+F| g",
  );
  assert.deepEqual(lines.at(-1), { kind: "same", text: "g", oldNo: 7, newNo: 8 });
});

test("a file that is not the one of the diff gives nothing", () => {
  assert.equal(fullFile(hunks, { before, after: after.replace("F", "X") }), null);
  assert.equal(fullFile(hunks, { before, after: `${after}h\n` }), null);
  assert.equal(fullFile(hunks, { before, after: after.replace("e", "E") }), null);
  assert.equal(fullFile(hunks, { before: "", after: "" }), null);
});

test("line ends do not count, and a hunk without context keeps its place", () => {
  assert.ok(fullFile(hunks, { before: before.replaceAll("\n", "\r\n"), after }));
  const added = hunksOf("@@ -1,0 +2 @@", "+x");
  assert.equal(fullFile(added, { before: text("a", "b"), after: text("a", "x", "b") })?.length, 3);
});
