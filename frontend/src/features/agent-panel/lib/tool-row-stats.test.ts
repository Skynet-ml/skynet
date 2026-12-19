/** Tests for a tool row's diff stat, elapsed time and subagent count. */

import assert from "node:assert/strict";
import test from "node:test";

import type { AgentToolCall } from "@/shared/ui/agent/types";

const { diffLineKinds, diffStat, elapsedParts, subagentProgress } = await import("./tool-row-stats.ts");

test("diffStat counts added and removed lines, not the file headers", () => {
  const diff = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,3 @@\n-old\n+new\n+more\n same";
  assert.deepEqual(diffStat([{ path: "x.py", change: "update", diff }]), { additions: 2, deletions: 1 });
  assert.equal(diffStat([{ path: "x.py", change: "update", diff: "" }]), null);
  assert.equal(diffStat([]), null);
});

test("diffStat counts a changed line that starts with +++ or --- inside a hunk", () => {
  // The removed line "-- note" shows as "--- note", the added "++ x" as "+++ x".
  const diff = "--- a/x.sql\n+++ b/x.sql\n@@ -1,2 +1,2 @@\n--- note\n+++ x\n same";
  assert.deepEqual(diffStat([{ path: "x.sql", change: "update", diff }]), { additions: 1, deletions: 1 });
  // A second file's headers after the first file's hunk are headers again.
  const two = `${diff}\n--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\n+b`;
  assert.deepEqual(diffStat([{ path: "x.sql", change: "update", diff: two }]), { additions: 2, deletions: 2 });
});

test("diffLineKinds marks a +++ or --- line inside a hunk as a change, so the diff view colors it", () => {
  const diff = "--- a/x.sql\n+++ b/x.sql\n@@ -1,2 +1,2 @@\n--- note\n+++ x\n same";
  assert.deepEqual(diffLineKinds(diff), ["other", "other", "hunk", "remove", "add", "other"]);
});

test("elapsedParts gives seconds, then minutes and seconds, then hours and minutes", () => {
  assert.deepEqual(elapsedParts(-5), { unit: "s", seconds: 0 });
  assert.deepEqual(elapsedParts(59_999), { unit: "s", seconds: 59 });
  assert.deepEqual(elapsedParts(65_000), { unit: "m", minutes: 1, seconds: "05" });
  assert.deepEqual(elapsedParts(3_725_000), { unit: "h", hours: 1, minutes: "02" });
});

test("subagentProgress counts every call that is no longer running", () => {
  const child = (status: AgentToolCall["status"]): AgentToolCall => ({
    id: status,
    tool: "Bash",
    reason: "",
    status,
    startedAt: 0,
    endedAt: null,
  });
  assert.deepEqual(subagentProgress([child("running"), child("done"), child("error")]), { settled: 2, total: 3 });
  assert.deepEqual(subagentProgress([]), { settled: 0, total: 0 });
});
