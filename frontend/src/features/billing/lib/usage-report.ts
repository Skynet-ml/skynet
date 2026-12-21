/**
 * Map the web account's usage rollup (GET /billing/usage) to the shapes the local Usage tab's
 * blocks read, so the web Usage tab shows the same blocks (SKY-1360).
 *
 * The rollup has no per-model time series, so this builds the sums directly instead of
 * through the local report's buckets. Ledger rows written before the token split carry no
 * split: their cost shows as "other" and their tokens as uncached input and output.
 */

import type { ProviderUsage, TokenReport } from "@/features/local-usage";
import type { BillingUsageResponse, BillingUsageSplit } from "@/shared/lib/api";

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;
const MICRO_USD = 1_000_000;

/** The period the rollup covers, as the page picked it. */
export interface UsagePeriodWindow {
  /** The number of days in the period. */
  days: number;
  /** The first and last calendar day of the period (YYYY-MM-DD, in ``timeZone``). */
  sinceDay: string;
  untilDay: string;
  timeZone: string;
}

/** The token sums of one rollup row; a missing field counts as zero. */
function rowTokens(row: BillingUsageSplit): {
  uncached: number;
  cached: number;
  cacheCreation: number;
  output: number;
  reasoning: number;
  total: number;
} {
  const input = row.input_tokens ?? 0;
  const output = row.output_tokens ?? 0;
  const cached = Math.min(row.cache_read_tokens ?? 0, input);
  const cacheCreation = Math.min(row.cache_write_tokens ?? 0, input - cached);
  return {
    uncached: input - cached - cacheCreation,
    cached,
    cacheCreation,
    output,
    reasoning: Math.min(row.reasoning_tokens ?? 0, output),
    total: input + output,
  };
}

/** Every calendar day from ``since`` to ``until``, both included. */
function days(since: string, until: string): string[] {
  const start = Date.parse(`${since}T00:00:00Z`);
  const end = Date.parse(`${until}T00:00:00Z`);
  if (Number.isNaN(start) || Number.isNaN(end)) return [];
  const keys: string[] = [];
  for (let cursor = start; cursor <= end; cursor += DAY_MS)
    keys.push(new Date(cursor).toISOString().slice(0, 10));
  return keys;
}

/** The 24 hour starts from ``since``, as the backend keys its hour buckets. */
function hours(since: string): string[] {
  const start = Date.parse(since);
  if (Number.isNaN(start)) return [];
  return Array.from({ length: 24 }, (_, hour) => new Date(start + hour * HOUR_MS).toISOString());
}

/**
 * Build the report frame and the sums the local Usage blocks show.
 *
 * Args:
 *   response: The web account's usage rollup.
 *   period: The period the page asked for.
 *   unknownModel: The label of spend with no model (sandbox compute).
 *
 * Returns:
 *   The report frame (period, resolution and zone) and the sums, or null sums when the
 *   period has no spend.
 */
export function usageReport(
  response: BillingUsageResponse,
  period: UsagePeriodWindow,
  unknownModel: string,
): { report: TokenReport; usage: ProviderUsage | null } {
  const hourly = response.resolution === "hour";
  const since = hourly ? new Date(response.start).toISOString() : undefined;
  const report: TokenReport = {
    days: period.days,
    time_zone: period.timeZone,
    resolution: hourly ? "hour" : "day",
    since_day: period.sinceDay,
    until_day: period.untilDay,
    since,
    until: hourly ? new Date(response.end).toISOString() : undefined,
    buckets: [],
    sessions: {},
    sources: [],
    pricing: { status: "ok", fetched_at: null, known_models: 0 },
  };
  if (response.by_model.length === 0) return { report, usage: null };

  const cost = response.billed_cents / 100;
  const usage: ProviderUsage = {
    provider: "skynet",
    cost,
    tokens: 0,
    uncached: 0,
    cached: 0,
    cacheCreation: 0,
    output: 0,
    reasoning: 0,
    cacheSavings: 0,
    sessions: 0,
    records: 0,
    unpricedShare: 0,
    costByType: { input: 0, cacheRead: 0, cacheWrite: 0, output: 0, other: 0 },
    costBySpeed: { standard: cost, fast: 0, ultrafast: 0, premium: 0 },
    models: [],
    series: [],
  };
  for (const row of response.by_model) {
    const tokens = rowTokens(row);
    usage.tokens += tokens.total;
    usage.uncached += tokens.uncached;
    usage.cached += tokens.cached;
    usage.cacheCreation += tokens.cacheCreation;
    usage.output += tokens.output;
    usage.reasoning += tokens.reasoning;
    usage.cacheSavings += (row.cache_savings_micro_usd ?? 0) / MICRO_USD;
    usage.records += row.runs;
    usage.costByType.input += (row.input_cost_micro_usd ?? 0) / MICRO_USD;
    usage.costByType.cacheRead += (row.cache_read_cost_micro_usd ?? 0) / MICRO_USD;
    usage.costByType.cacheWrite += (row.cache_write_cost_micro_usd ?? 0) / MICRO_USD;
    usage.costByType.output += (row.output_cost_micro_usd ?? 0) / MICRO_USD;
    usage.models.push({
      model: row.model ?? unknownModel,
      cost: row.cents / 100,
      tokens: tokens.total,
      records: row.runs,
      unpricedRecords: 0,
      unpriced: false,
    });
  }
  const { input, cacheRead, cacheWrite, output } = usage.costByType;
  usage.costByType.other = Math.max(0, cost - (input + cacheRead + cacheWrite + output));
  usage.models.sort(
    (a, b) => b.cost - a.cost || b.tokens - a.tokens || a.model.localeCompare(b.model),
  );

  const keys = hourly && since ? hours(since) : days(period.sinceDay, period.untilDay);
  const series = new Map(keys.map((key) => [key, { key, cost: 0, tokens: 0 }]));
  const rows = hourly ? (response.by_hour ?? []) : response.by_day;
  for (const row of rows) {
    const key = hourly && row.hour_start ? row.hour_start : row.date;
    const point = series.get(key) ?? { key, cost: 0, tokens: 0 };
    point.cost += row.billed_cents / 100;
    point.tokens += rowTokens(row).total;
    series.set(key, point);
  }
  usage.series = [...series.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  return { report, usage };
}
