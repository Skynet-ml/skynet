import assert from "node:assert/strict";
import test from "node:test";
import type { WorkflowStep } from "../types";
import { fileName, groupSteps } from "./steps.ts";

const at = (minute: number) => new Date(minute * 60_000).toISOString();
const step = (name: string, from: number, to?: number): WorkflowStep => ({
  name,
  kind: "step",
  status: to === undefined ? "running" : "completed",
  attempts: 1,
  startedAt: at(from),
  endedAt: to === undefined ? undefined : at(to),
});
const names = (steps: WorkflowStep[]) => groupSteps(steps).map((g) => g.map((s) => s.name));

test("steps that follow each other stay apart, also when one ends as the next starts", () => {
  assert.deepEqual(names([step("b", 2, 3), step("a", 0, 2)]), [["a"], ["b"]]);
});

test("steps that overlap make one group", () => {
  assert.deepEqual(names([step("a", 0, 1), step("b", 1, 5), step("c", 2), step("d", 6)]), [
    ["a"],
    ["b", "c"],
    ["d"],
  ]);
});

test("a new file gets .ts only when it has no script ending", () => {
  assert.equal(fileName(" release "), "release.ts");
  assert.equal(fileName("release.mjs"), "release.mjs");
  assert.equal(fileName("v1.2"), "v1.2.ts");
  assert.equal(fileName(" "), "");
});
