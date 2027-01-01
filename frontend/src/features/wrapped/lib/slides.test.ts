import assert from "node:assert/strict";
import { test } from "node:test";

import type { WrappedReport } from "../types.ts";
import { bestRanking, familyStory, monthlyPace, shownFamilies, slidesOf } from "./slides.ts";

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

test("the computers have a slide only when the report compares them", () => {
  const byComputer = [{ name: "Office", usd: 3 }, { name: "Laptop", usd: 1 }];
  assert.deepEqual(slidesOf({ ...small, byComputer }), ["start", "computers", "title", "finale"]);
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

test("the family story counts the leaders and the switches", () => {
  const part = (shares: Record<string, number> | null) => ({ start: "2026-03-01", shares });
  const year = [
    part({ claude: 0.9, codex: 0.1 }),
    part(null),
    part({ claude: 0.2, codex: 0.795, pi: 0.005 }),
    part({ claude: 1 }),
  ];
  assert.deepEqual(familyStory(year), { leaders: ["claude", "codex"], switches: 2 });
  assert.deepEqual(shownFamilies(year), ["claude", "codex"]);
  assert.equal(familyStory([part({ other: 0.6, claude: 0.4 })]), null);
  assert.equal(familyStory([part(null)]), null);
  assert.deepEqual(slidesOf({ ...small, families: year }).slice(0, 2), ["start", "families"]);
});

test("the title slide has the first place, and the ranking slide the next one", () => {
  const place = (stat: "night" | "agents" | "phone") => ({ stat, value: 1, typical: 0, topPercent: 5 });
  assert.equal(bestRanking({ ...small, rankings: [place("night")] }), undefined);
  const placed = { ...small, peakAgents: 9, rankings: [place("night"), place("agents"), place("phone")] };
  assert.equal(bestRanking(placed)?.stat, "phone");
  const workday = { day: "2026-03-01", agentHours: 30, chats: [30] };
  assert.deepEqual(slidesOf({ ...placed, workday }), ["start", "ranking", "agents", "workday", "title", "finale"]);
});
