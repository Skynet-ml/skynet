import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { WS_METHODS, type T3WrappedReport } from "../src/t3.ts";
import { createWrapped, toReport } from "../src/wrapped.ts";

const model = (name: string) => ({ name, icon: "codex" }) as never;

test("the parts of a full year keep their numbers and lose their chat ids", () => {
  const report = toReport({
    year: 2026, prompts: 40, settledThreads: 7, daily: [{ day: "2026-03-01", prompts: 40 }], peakAgents: 3, title: "airTrafficController",
    mainModel: { ranking: [{ model: model("A"), days: 9 }] },
    spend: { since: "2026-01-02", totalUsd: 5, models: [{ model: model("A"), usd: 4 }], restUsd: 1 },
    handoffs: [{ from: model("A"), to: model("B"), tasks: 2 }],
    hours: { prompts: Array(24).fill(1), busiest: 4, quiet: { from: 1, length: 5 } },
    away: { startedAt: 1, endedAt: 9, agentHours: 2, spans: [{ threadId: "secret", startedAt: 1, endedAt: 5 }] },
    longestThread: { threadId: "secret", prompts: 12, days: [{ day: "2026-03-01", prompts: 12 }] },
    workday: { day: "2026-03-01", agentHours: 30, threads: [{ threadId: "secret", hours: 20 }, { threadId: "secret", hours: 10 }] },
  } as unknown as T3WrappedReport);
  assert.deepEqual(report, {
    year: 2026, prompts: 40, chatsDone: 7, daily: [{ day: "2026-03-01", prompts: 40 }], peakAgents: 3, title: "controller",
    mainModels: [{ model: "A", days: 9 }],
    spend: { since: "2026-01-02", totalUsd: 5, models: [{ model: "A", usd: 4 }], restUsd: 1 },
    handoffs: [{ from: "A", to: "B", tasks: 2 }],
    hours: { prompts: Array(24).fill(1), quiet: { from: 1, length: 5 } },
    away: { start: 1, end: 9, agentHours: 2, runs: [{ start: 1, end: 5 }] },
    longestChat: { prompts: 12, days: [{ day: "2026-03-01", prompts: 12 }] },
    workday: { day: "2026-03-01", agentHours: 30, chats: [20, 10] },
  });
  assert.ok(!JSON.stringify(report).includes("secret"));
});

test("a failed read stays a failure", async () => {
  const connection = { call: async (tag: string) => { assert.equal(tag, WS_METHODS.serverGetWrappedHistory); throw new Error("no"); } };
  await assert.rejects(createWrapped({ connection } as unknown as Context).read("UTC"), /no/);
});
