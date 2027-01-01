import assert from "node:assert/strict";
import { test } from "node:test";
import type { DiffLine } from "@/features/submit/diff";
import type { Guide, GuideExcerpt, GuideFile } from "./types.ts";
import { excerptLines, guideView } from "./tour.ts";

const guide: Guide = { head: "a", writtenAt: "", writer: "Codex", stops: [] };
const hunk: DiffLine[] = [
  { kind: "same", text: "one", oldNo: 1, newNo: 1 },
  { kind: "del", text: "two", oldNo: 2 },
  { kind: "add", text: "TWO", newNo: 2 },
  { kind: "same", text: "three", oldNo: 3, newNo: 3 },
];
const file: GuideFile = { path: "a.ts", additions: 1, deletions: 1, hunks: [hunk] };
const range = (side: "new" | "old", start: number, end: number): GuideExcerpt => ({
  path: "a.ts",
  side,
  start,
  end,
  caption: null,
});
const texts = (lines: DiffLine[]) => lines.map((line) => line.text);

test("an excerpt brings the lines that it replaces", () => {
  assert.deepEqual(texts(excerptLines(file, range("new", 2, 3))), ["two", "TWO", "three"]);
  assert.deepEqual(texts(excerptLines(file, range("new", 3, 3))), ["three"]);
  assert.deepEqual(texts(excerptLines(file, range("old", 2, 2))), ["two"]);
});

test("an excerpt that is not in the change is empty", () => {
  assert.deepEqual(excerptLines(file, range("new", 40, 50)), []);
  assert.deepEqual(excerptLines({ ...file, hunks: null }, range("new", 1, 1)), []);
  assert.deepEqual(excerptLines(undefined, range("new", 1, 1)), []);
});

test("a guide stays on screen when it is out of date or being rewritten", () => {
  assert.equal(guideView(null, null, "a").screen, "none");
  assert.equal(guideView(guide, null, "a").stale, false);
  const run = { status: "running", head: "b", startedAt: "", activity: null } as const;
  assert.deepEqual(guideView(guide, run, "b"), {
    screen: "ready",
    stale: true,
    running: true,
    failed: false,
  });
});

test("a failure counts only for the commit that is there now", () => {
  const run = { status: "failed", head: "a", detail: "" } as const;
  assert.equal(guideView(null, run, "a").screen, "failed");
  assert.equal(guideView(null, run, "b").screen, "none");
});
