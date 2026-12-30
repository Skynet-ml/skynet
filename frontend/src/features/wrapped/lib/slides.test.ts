import assert from "node:assert/strict";
import { test } from "node:test";

import type { WrappedReport } from "../types.ts";
import { monthlyPace, slidesOf } from "./slides.ts";

const small: WrappedReport = {
  year: 2026,
  prompts: 40,
  chatsDone: 3,
  daily: [{ day: "2026-03-01", prompts: 40 }],
  peakAgents: 1,
  title: "regular",
};

test("a slide without data is left out", () => {
  assert.deepEqual(slidesOf(small), ["start", "title", "finale"]);
  assert.deepEqual(slidesOf({ ...small, mainModels: [], handoffs: [] }), [
    "start",
    "title",
    "finale",
  ]);
});

test("the agents slide shows only when no other slide tells about agents", () => {
  assert.ok(slidesOf({ ...small, peakAgents: 4 }).includes("agents"));
  const workday = { day: "2026-03-01", agentHours: 30, chats: [30] };
  assert.ok(!slidesOf({ ...small, peakAgents: 4, workday }).includes("agents"));
});

test("the pace is the average of the active days in a month", () => {
  const daily = [
    { day: "2026-03-01", prompts: 10 },
    { day: "2026-03-09", prompts: 21 },
    { day: "2026-05-01", prompts: 4 },
  ];
  assert.deepEqual(monthlyPace(daily), [
    { month: "2026-03", prompts: 16 },
    { month: "2026-05", prompts: 4 },
  ]);
});
