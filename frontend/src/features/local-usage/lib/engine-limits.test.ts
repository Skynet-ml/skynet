import assert from "node:assert/strict";
import { test } from "node:test";
import type { CliUsageReport } from "./cli-usage.ts";
import { type EngineLimit, lacksLimits, withEngineLimits } from "./engine-limits.ts";

const report = {
  generated_at: "2026-12-14T12:00:00+00:00",
  windows: [],
  clis: [
    { cli: "claude", last_used_at: null, windows: {}, quota: { status: "ok", windows: [{ window: "5h", used_percent: 40, resets_at: null }] } },
    {
      cli: "codex",
      last_used_at: null,
      windows: {},
      quota: { status: "unavailable", windows: [] },
      accounts: [
        { id: "first", name: null, quota: { status: "unavailable", windows: [] } },
        { id: "work", name: null, quota: { status: "loading", windows: [] } },
      ],
    },
  ],
} as unknown as CliUsageReport;
const limits: EngineLimit[] = [
  { account: "claude-code", kind: "session", label: "5 hours", modelIds: null, usedPercent: 99, resetsAt: null },
  { account: "codex-cli", kind: "session", label: "5 hours", modelIds: null, usedPercent: 12, resetsAt: "2026-12-14T15:00:00Z" },
  { account: "codex-cli", kind: "weekly", label: "Spark", modelIds: ["spark"], usedPercent: 7, resetsAt: null },
  { account: "codex-cli", kind: "weekly", label: "Weekly", modelIds: null, usedPercent: null, resetsAt: null },
];
const id = (provider: string, account?: string | null) =>
  account && account !== "first" ? `${provider}-${account}` : provider;

void test("the engine fills only the limits that Skynet does not have", () => {
  assert.equal(lacksLimits(report), true);
  const [claude, codex] = withEngineLimits(report, limits, id).clis;
  assert.equal(claude!.quota.windows[0]!.used_percent, 40);
  const filled = {
    status: "ok",
    windows: [{ window: "5h", used_percent: 12, resets_at: "2026-12-14T15:00:00Z" }],
    models: [{ name: "Spark", used_percent: 7, resets_at: null }],
  };
  assert.deepEqual(codex!.quota, filled);
  assert.deepEqual(codex!.accounts!.map((each) => each.quota), [filled, { status: "loading", windows: [] }]);
});

void test("without engine limits the report stays the same", () => {
  assert.deepEqual(withEngineLimits(report, [], id), report);
});
