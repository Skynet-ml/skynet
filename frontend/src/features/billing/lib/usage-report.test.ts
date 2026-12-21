import { test } from "node:test";
import assert from "node:assert/strict";
import type { BillingUsageResponse } from "@/shared/lib/api";
import { usageReport, type UsagePeriodWindow } from "./usage-report.ts";

const WEEK: UsagePeriodWindow = {
  days: 3,
  sinceDay: "2026-12-01",
  untilDay: "2026-12-03",
  timeZone: "Asia/Jerusalem",
  hourly: false,
};

function response(extra: Partial<BillingUsageResponse> = {}): BillingUsageResponse {
  return {
    start: "2026-11-30T22:00:00.000Z",
    end: "2026-12-03T12:00:00.000Z",
    billed_cents: 150,
    runs: 3,
    by_day: [
      {
        date: "2026-12-02",
        billed_cents: 150,
        runs: 3,
        input_tokens: 1000,
        output_tokens: 200,
      },
    ],
    by_model: [
      {
        model: "gpt-x",
        cents: 100,
        runs: 2,
        input_tokens: 1000,
        output_tokens: 200,
        cache_read_tokens: 600,
        cache_write_tokens: 100,
        reasoning_tokens: 50,
        input_cost_micro_usd: 200_000,
        cache_read_cost_micro_usd: 100_000,
        cache_write_cost_micro_usd: 100_000,
        output_cost_micro_usd: 600_000,
        cache_savings_micro_usd: 400_000,
      },
      // A legacy row: no split, so its cost is "other" and it has no tokens.
      { model: null, cents: 50, runs: 1 },
    ],
    entries: [],
    ...extra,
  };
}

test("maps the token split, the cost by type and the savings", () => {
  const { report, usage } = usageReport(response(), WEEK, "Sandbox");
  assert.ok(usage);
  assert.equal(report.resolution, "day");
  assert.equal(report.time_zone, "Asia/Jerusalem");
  assert.equal(usage.cost, 1.5);
  assert.equal(usage.tokens, 1200);
  assert.equal(usage.cached, 600);
  assert.equal(usage.cacheCreation, 100);
  assert.equal(usage.uncached, 300);
  assert.equal(usage.output, 200);
  assert.equal(usage.reasoning, 50);
  assert.equal(usage.cacheSavings, 0.4);
  assert.equal(usage.records, 3);
  assert.deepEqual(usage.costByType, {
    input: 0.2,
    cacheRead: 0.1,
    cacheWrite: 0.1,
    output: 0.6,
    other: 0.5,
  });
  // No fast or premium spend, so the speed bar stays hidden.
  assert.deepEqual(usage.costBySpeed, { standard: 1.5, fast: 0, ultrafast: 0, premium: 0 });
  assert.deepEqual(
    usage.models.map((row) => [row.model, row.cost, row.tokens]),
    [
      ["gpt-x", 1, 1200],
      ["Sandbox", 0.5, 0],
    ],
  );
});

test("fills every day of the period, with zeros where nothing was billed", () => {
  const { usage } = usageReport(response(), WEEK, "Sandbox");
  assert.deepEqual(usage?.series, [
    { key: "2026-12-01", cost: 0, tokens: 0 },
    { key: "2026-12-02", cost: 1.5, tokens: 1200 },
    { key: "2026-12-03", cost: 0, tokens: 0 },
  ]);
});

test("uses the 24 hour buckets of an hourly response", () => {
  const start = "2026-12-02T10:30:00.000Z";
  const { report, usage } = usageReport(
    response({
      start,
      end: "2026-12-03T10:30:00.000Z",
      resolution: "hour",
      by_hour: [
        {
          date: "2026-12-02",
          hour_start: "2026-12-02T12:30:00.000Z",
          billed_cents: 150,
          runs: 3,
          input_tokens: 10,
          output_tokens: 5,
        },
      ],
    }),
    { ...WEEK, days: 1, sinceDay: "2026-12-02", hourly: true },
    "Sandbox",
  );
  assert.equal(report.resolution, "hour");
  assert.equal(report.since, start);
  assert.equal(usage?.series.length, 24);
  assert.deepEqual(usage?.series[2], { key: "2026-12-02T12:30:00.000Z", cost: 1.5, tokens: 15 });
  assert.equal(usage?.series[0].key, start);
});

test("a custom one-day range stays daily, as on local, also when the backend answers hourly", () => {
  const day = { ...WEEK, days: 1, sinceDay: "2026-12-02", untilDay: "2026-12-02" };
  const { report, usage } = usageReport(
    response({
      start: "2026-12-01T22:00:00.000Z",
      end: "2026-12-02T21:59:59.999Z",
      resolution: "hour",
      by_hour: [
        {
          date: "2026-12-02",
          hour_start: "2026-12-02T12:00:00.000Z",
          billed_cents: 150,
          runs: 3,
          input_tokens: 10,
          output_tokens: 5,
        },
      ],
    }),
    day,
    "Sandbox",
  );
  assert.equal(report.resolution, "day");
  assert.equal(report.since, undefined);
  assert.deepEqual(usage?.series, [{ key: "2026-12-02", cost: 1.5, tokens: 1200 }]);
});

test("an empty period has no sums, so the blocks show their empty text", () => {
  const { usage } = usageReport(
    response({ billed_cents: 0, runs: 0, by_day: [], by_model: [] }),
    WEEK,
    "Sandbox",
  );
  assert.equal(usage, null);
});
