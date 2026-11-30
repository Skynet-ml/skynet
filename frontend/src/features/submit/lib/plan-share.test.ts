import assert from "node:assert/strict";
import { test } from "node:test";
import type { CliUsageReport } from "@/features/local-usage";
import type { ModelConfig } from "@/shared/types/api";

const {
  DEFAULT_PLAN_SHARE_PERCENT,
  normalizePlanShares,
  planLimits,
  planRemainder,
  planReadings,
  planRemainders,
  planShareOver,
  planShareRefused,
  planSharesRequest,
  syncPlanShares,
} = await import("./plan-share.ts");

const totals = { calls: 0, failed_calls: 0, runs: 0, input_tokens: 0, output_tokens: 0 };

function report(
  quotas: Partial<Record<"codex" | "claude", CliUsageReport["clis"][number]["quota"]>>,
): CliUsageReport {
  return {
    generated_at: "2026-11-28T00:00:00Z",
    windows: ["5h", "7d"],
    clis: Object.entries(quotas).map(([cli, quota]) => ({
      cli: cli as "codex" | "claude",
      last_used_at: null,
      cap: null,
      windows: { "5h": totals, "7d": totals },
      quota: quota!,
    })),
  };
}

const usage = report({
  codex: {
    status: "ok",
    windows: [
      { window: "5h", used_percent: 10, resets_at: null },
      { window: "7d", used_percent: 40, resets_at: null },
    ],
  },
  claude: {
    status: "ok",
    windows: [{ window: "7d", used_percent: 97, resets_at: null }],
    models: [
      { name: "Opus", used_percent: 20, resets_at: null },
      { name: "Sonnet", used_percent: 50, resets_at: null },
    ],
  },
});

const codex: ModelConfig = { name: "gpt-5", token_source: "subscription", cli_provider: "codex" };
const opus: ModelConfig = {
  name: "claude-opus-4-1",
  token_source: "subscription",
  cli_provider: "claude",
};
const managed: ModelConfig = { name: "claude-sonnet-4", token_source: "managed" };

test("each subscription CLI gives its weekly plan, and Claude its matching model limits", () => {
  assert.deepEqual(planLimits([opus, codex, managed], usage), [
    { cli: "codex", limit: "weekly" },
    { cli: "claude", limit: "weekly" },
    { cli: "claude", limit: "model:Opus" },
  ]);
  assert.deepEqual(planLimits([managed], usage), []);
  assert.deepEqual(planLimits([opus], null), [{ cli: "claude", limit: "weekly" }]);
});

test("the remainder is 100 minus the used percent, and null without a reading", () => {
  assert.equal(planRemainder(usage, { cli: "codex", limit: "weekly" }), 60);
  assert.equal(planRemainder(usage, { cli: "claude", limit: "model:Opus" }), 80);
  assert.equal(planRemainder(usage, { cli: "claude", limit: "model:Haiku" }), null);
  assert.equal(planRemainder(null, { cli: "codex", limit: "weekly" }), null);
  const offline = report({ codex: { status: "unavailable", windows: [] } });
  assert.equal(planRemainder(offline, { cli: "codex", limit: "weekly" }), null);
  assert.deepEqual(planRemainders(offline, [{ cli: "codex", limit: "weekly" }]), []);
});

test("sync adds new limits at the default, keeps known shares, and drops unused ones", () => {
  const limits = planLimits([opus, codex], usage);
  const first = syncPlanShares([], limits, usage);
  assert.deepEqual(
    first.map((share) => share.percent),
    [DEFAULT_PLAN_SHARE_PERCENT, DEFAULT_PLAN_SHARE_PERCENT, DEFAULT_PLAN_SHARE_PERCENT],
  );
  assert.equal(syncPlanShares(first, limits, usage), first);
  const edited = first.map((share) => (share.cli === "codex" ? { ...share, percent: 30 } : share));
  const onlyCodex = syncPlanShares(edited, planLimits([codex], usage), usage);
  assert.deepEqual(onlyCodex, [{ cli: "codex", limit: "weekly", percent: 30 }]);
});

test("sync keeps a saved model share while the report has not loaded", () => {
  const saved = [
    { cli: "claude" as const, limit: "weekly" as const, percent: 5 },
    { cli: "claude" as const, limit: "model:Opus" as const, percent: 9 },
  ];
  assert.equal(syncPlanShares(saved, planLimits([opus], null), null), saved);
  assert.deepEqual(syncPlanShares(saved, planLimits([opus], null), usage), [saved[0]]);
});

test("sync keeps a saved model share while that CLI's reading is not ok", () => {
  const saved = [
    { cli: "claude" as const, limit: "weekly" as const, percent: 5 },
    { cli: "claude" as const, limit: "model:Opus" as const, percent: 9 },
  ];
  const failed = report({ claude: { status: "unavailable", windows: [] } });
  assert.equal(syncPlanShares(saved, planLimits([opus], failed), failed), saved);
  // A reading of another CLI does not make Claude's model limits known.
  const codexOnly = report({ codex: { status: "ok", windows: [] } });
  assert.equal(syncPlanShares(saved, planLimits([opus], codexOnly), codexOnly), saved);
  // A model share of a CLI the run no longer uses still leaves.
  assert.deepEqual(syncPlanShares(saved, planLimits([codex], failed), failed), [
    { cli: "codex", limit: "weekly", percent: DEFAULT_PLAN_SHARE_PERCENT },
  ]);
});

test("a share above its known remainder blocks; an unknown remainder does not", () => {
  const remainders = planRemainders(usage, planLimits([opus, codex], usage));
  assert.equal(planShareOver([{ cli: "claude", limit: "weekly", percent: 3 }], remainders), null);
  assert.deepEqual(planShareOver([{ cli: "claude", limit: "weekly", percent: 4 }], remainders), {
    cli: "claude",
    limit: "weekly",
    percent: 4,
    remaining: 3,
  });
  assert.equal(planShareOver([{ cli: "codex", limit: "weekly", percent: 90 }], []), null);
});

test("both server plan-share refusals hold the setup", () => {
  assert.equal(planShareRefused("budget.plan_share_above_remainder"), true);
  assert.equal(planShareRefused("budget.plan_share_limit_missing"), true);
  assert.equal(planShareRefused("budget.invalid"), false);
  assert.equal(planShareRefused(undefined), false);
});

// The same cases as the agent panel's parsePlanShares test, so both parsers keep one rule.
const GOOD_SHARES = [
  { cli: "codex", limit: "weekly", percent: 5 },
  { cli: "claude", limit: "model:Opus 4.1", percent: 2.5 },
  { cli: "codex", limit: "model:gpt", percent: 100 },
];
const BAD_SHARES = [
  { cli: "gemini", limit: "weekly", percent: 5 },
  { cli: "codex", limit: "daily", percent: 5 },
  { cli: "codex", limit: "model:", percent: 5 },
  { cli: "codex", limit: `model:${"x".repeat(200)}`, percent: 5 },
  { cli: "codex", limit: "weekly", percent: "5" },
  { cli: "codex", limit: "weekly", percent: Number.NaN },
  { cli: "codex", limit: "weekly", percent: Number.POSITIVE_INFINITY },
  { cli: "codex", limit: "weekly", percent: 0 },
  { cli: "codex", limit: "weekly", percent: -1 },
  { cli: "codex", limit: "weekly", percent: 100.5 },
  null,
];

test("normalize keeps well-formed entries as given and drops the rest", () => {
  assert.equal(normalizePlanShares("x"), null);
  assert.deepEqual(normalizePlanShares([...GOOD_SHARES, ...BAD_SHARES]), GOOD_SHARES);
  for (const bad of BAD_SHARES) assert.deepEqual(normalizePlanShares([bad]), []);
});

test("normalize keeps the first entry of each limit", () => {
  assert.deepEqual(
    normalizePlanShares([
      { cli: "codex", limit: "weekly", percent: 2 },
      { cli: "codex", limit: "weekly", percent: 9 },
    ]),
    [{ cli: "codex", limit: "weekly", percent: 2 }],
  );
});

test("the request sends shares only for a capped This Mac run", () => {
  const shares = [{ cli: "codex" as const, limit: "weekly" as const, percent: 5 }];
  assert.deepEqual(planSharesRequest(true, false, shares), shares);
  assert.equal(planSharesRequest(true, true, shares), null);
  assert.equal(planSharesRequest(false, false, shares), null);
});

test("the agent sees every limit a share may name, with null for no reading", () => {
  const limits = [
    { cli: "codex" as const, limit: "weekly" as const },
    { cli: "claude" as const, limit: "weekly" as const },
  ];
  const held = { cli: "claude" as const, limit: "model:Opus" as const, percent: 5 };
  const readings = planReadings(
    limits,
    [{ ...limits[0], percent: 5 }, held],
    [{ ...limits[0], remaining_percent: 60 }],
  );
  assert.deepEqual(readings, [
    { cli: "codex", limit: "weekly", remaining_percent: 60 },
    { cli: "claude", limit: "weekly", remaining_percent: null },
    { cli: "claude", limit: "model:Opus", remaining_percent: null },
  ]);
});
