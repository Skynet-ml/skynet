/**
 * The token usage report of the local CLIs, and its sums for one CLI.
 *
 * The backend (GET /local/cli-usage/tokens) reads the CLIs' own logs and
 * prices each record. This file checks the shape and sums the buckets the
 * way T3 Code's usage page does (packages/shared/src/usageMerge.ts and
 * apps/web/src/components/usage/usageBreakdown.ts), MIT License,
 * Copyright (c) T3 Tools Inc.
 */

export interface TokenTotals {
  uncached_input_tokens: number;
  cached_input_tokens: number;
  cache_creation_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
}

export interface CategoryCost {
  input: number;
  cache_read: number;
  cache_write: number;
  output: number;
}

export interface TokenBucket {
  day: string;
  hour_start?: string;
  provider: string;
  model: string;
  totals: TokenTotals;
  cost_usd: number;
  cache_savings_usd: number;
  category_cost_usd: CategoryCost | null;
  fast_cost_usd: number;
  ultrafast_cost_usd: number;
  speed_premium_usd: number;
  cost_source: "modelPriced" | "providerReported" | "unpriced";
  records: number;
  unpriced_records: number;
  unpriced_tokens: number;
}

export interface TokenSource {
  provider: string;
  status: "ok" | "missing" | "partial";
  scanned_files: number;
  malformed_records: number;
}

export interface TokenReport {
  days: number;
  time_zone: string;
  resolution: "hour" | "day";
  since_day: string;
  until_day: string;
  since?: string;
  until?: string;
  buckets: TokenBucket[];
  sessions: Record<string, number>;
  sources: TokenSource[];
  pricing: { status: string; fetched_at: string | null; known_models: number };
  /** Only from the chat engine: the accounts that it does not count before the user allows it. */
  access_requests?: Array<{ account: string; driver: string; folders: string[] }>;
}

/** Return the report when the response has its shape, else null; a bad body must not break the page. */
export function parseTokenReport(value: unknown): TokenReport | null {
  if (typeof value !== "object" || value === null) return null;
  const report = value as Partial<TokenReport>;
  if (
    typeof report.days !== "number" ||
    (report.resolution !== "hour" && report.resolution !== "day") ||
    typeof report.since_day !== "string" ||
    typeof report.until_day !== "string" ||
    !Array.isArray(report.buckets) ||
    !Array.isArray(report.sources)
  ) {
    return null;
  }
  const buckets = report.buckets.filter(
    (bucket): bucket is TokenBucket =>
      typeof bucket === "object" &&
      bucket !== null &&
      typeof bucket.provider === "string" &&
      typeof bucket.model === "string" &&
      typeof bucket.day === "string" &&
      typeof bucket.totals === "object" &&
      bucket.totals !== null &&
      typeof bucket.cost_usd === "number",
  );
  return {
    ...(report as TokenReport),
    buckets,
    sessions:
      typeof report.sessions === "object" && report.sessions !== null ? report.sessions : {},
  };
}

/** All tokens of a bucket: input of every kind plus output. Reasoning is a part of output. */
export function processedTokens(totals: TokenTotals): number {
  return (
    totals.uncached_input_tokens +
    totals.cached_input_tokens +
    totals.cache_creation_tokens +
    totals.output_tokens
  );
}

export interface ModelRow {
  model: string;
  cost: number;
  tokens: number;
  records: number;
  unpricedRecords: number;
  /** True when no record of the model has a price, so its cost reads "Unpriced". */
  unpriced: boolean;
}

export interface PeriodPoint {
  /** The day ("2026-12-05") or the hour start (ISO) of the point. */
  key: string;
  cost: number;
  tokens: number;
}

export interface ProviderUsage {
  provider: string;
  cost: number;
  tokens: number;
  uncached: number;
  cached: number;
  cacheCreation: number;
  output: number;
  reasoning: number;
  cacheSavings: number;
  sessions: number;
  records: number;
  /** The share of tokens with no price, 0 to 1; the cost total leaves them out. */
  unpricedShare: number;
  /** The cost split by token type; ``other`` is the cost of records the provider reports as one sum. */
  costByType: {
    input: number;
    cacheRead: number;
    cacheWrite: number;
    output: number;
    other: number;
  };
  models: ModelRow[];
  /** One point for each day or hour of the period, oldest first, with zeros where nothing ran. */
  series: PeriodPoint[];
}

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;

/** Every calendar day from ``since`` to ``until``, both included. */
export function enumerateDays(since: string, until: string): string[] {
  const start = Date.parse(`${since}T00:00:00Z`);
  const end = Date.parse(`${until}T00:00:00Z`);
  if (Number.isNaN(start) || Number.isNaN(end)) return [];
  const days: string[] = [];
  for (let cursor = start; cursor <= end; cursor += DAY_MS)
    days.push(new Date(cursor).toISOString().slice(0, 10));
  return days;
}

/** The start of each of the 24 hour slots from ``since``, the backend's past-day window. */
export function enumerateHourStarts(since: string): string[] {
  const start = Date.parse(since);
  if (Number.isNaN(start)) return [];
  return Array.from({ length: 24 }, (_, hour) => new Date(start + hour * HOUR_MS).toISOString());
}

/** The period points of a report with no values, so a quiet day still shows as zero. */
function emptySeries(report: TokenReport): Map<string, PeriodPoint> {
  const keys =
    report.resolution === "hour" && report.since
      ? enumerateHourStarts(report.since)
      : enumerateDays(report.since_day, report.until_day);
  return new Map(keys.map((key) => [key, { key, cost: 0, tokens: 0 }]));
}

/** The cost of a bucket that the provider reported as one sum, with no split by token type. */
function unsplitCost(bucket: TokenBucket): number {
  if (bucket.category_cost_usd === null) return bucket.cost_usd;
  const { input, cache_read, cache_write, output } = bucket.category_cost_usd;
  return Math.max(0, bucket.cost_usd - (input + cache_read + cache_write + output));
}

/**
 * Sum the buckets of one provider.
 *
 * Args:
 *   report: The token report.
 *   provider: The provider id, such as "claude".
 *
 * Returns:
 *   The provider's sums, or null when the report has no bucket for it.
 */
export function providerUsage(report: TokenReport, provider: string): ProviderUsage | null {
  const buckets = report.buckets.filter((bucket) => bucket.provider === provider);
  if (buckets.length === 0) return null;
  const usage: ProviderUsage = {
    provider,
    cost: 0,
    tokens: 0,
    uncached: 0,
    cached: 0,
    cacheCreation: 0,
    output: 0,
    reasoning: 0,
    cacheSavings: 0,
    sessions: report.sessions[provider] ?? 0,
    records: 0,
    unpricedShare: 0,
    costByType: { input: 0, cacheRead: 0, cacheWrite: 0, output: 0, other: 0 },
    models: [],
    series: [],
  };
  const models = new Map<string, ModelRow>();
  const series = emptySeries(report);
  let unpricedTokens = 0;
  for (const bucket of buckets) {
    const tokens = processedTokens(bucket.totals);
    usage.cost += bucket.cost_usd;
    usage.tokens += tokens;
    usage.uncached += bucket.totals.uncached_input_tokens;
    usage.cached += bucket.totals.cached_input_tokens;
    usage.cacheCreation += bucket.totals.cache_creation_tokens;
    usage.output += bucket.totals.output_tokens;
    usage.reasoning += bucket.totals.reasoning_tokens;
    usage.cacheSavings += bucket.cache_savings_usd;
    usage.records += bucket.records;
    unpricedTokens += bucket.unpriced_tokens;
    if (bucket.category_cost_usd !== null) {
      usage.costByType.input += bucket.category_cost_usd.input;
      usage.costByType.cacheRead += bucket.category_cost_usd.cache_read;
      usage.costByType.cacheWrite += bucket.category_cost_usd.cache_write;
      usage.costByType.output += bucket.category_cost_usd.output;
    }
    usage.costByType.other += unsplitCost(bucket);
    const row = models.get(bucket.model) ?? {
      model: bucket.model,
      cost: 0,
      tokens: 0,
      records: 0,
      unpricedRecords: 0,
      unpriced: false,
    };
    row.cost += bucket.cost_usd;
    row.tokens += tokens;
    row.records += bucket.records;
    row.unpricedRecords += bucket.unpriced_records;
    models.set(bucket.model, row);
    const key = report.resolution === "hour" && bucket.hour_start ? bucket.hour_start : bucket.day;
    const point = series.get(key) ?? { key, cost: 0, tokens: 0 };
    point.cost += bucket.cost_usd;
    point.tokens += tokens;
    series.set(key, point);
  }
  usage.unpricedShare = usage.tokens > 0 ? unpricedTokens / usage.tokens : 0;
  usage.models = [...models.values()]
    .map((row) => ({ ...row, unpriced: row.records > 0 && row.unpricedRecords >= row.records }))
    .sort((a, b) => b.cost - a.cost || b.tokens - a.tokens || a.model.localeCompare(b.model));
  usage.series = [...series.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  return usage;
}

/** The models sorted for the tokens view: most tokens first, then most cost. */
export function sortModelsByTokens(models: readonly ModelRow[]): ModelRow[] {
  return [...models].sort(
    (a, b) => b.tokens - a.tokens || b.cost - a.cost || a.model.localeCompare(b.model),
  );
}

/** Tokens by type, as T3 Code splits them: thinking is the part of output that was reasoning. */
export function tokenTypes(usage: ProviderUsage): {
  input: number;
  cacheRead: number;
  cacheWrite: number;
  thinking: number;
  output: number;
} {
  const thinking = Math.min(usage.output, usage.reasoning);
  return {
    input: usage.uncached,
    cacheRead: usage.cached,
    cacheWrite: usage.cacheCreation,
    thinking,
    output: usage.output - thinking,
  };
}

/** The hidden models as the device choice keeps them: `provider/model`, one on each line. */
const hiddenKey = (provider: string, model: string) => `${provider}/${model}`;

/** The models of one provider that the user took out of the report. */
export function hiddenModels(stored: string, provider: string): Set<string> {
  const start = `${provider}/`;
  return new Set(
    stored
      .split("\n")
      .filter((line) => line.startsWith(start))
      .map((line) => line.slice(start.length)),
  );
}

/** The stored choice after the hidden models of one provider change; the other providers stay. */
export function withHiddenModels(
  stored: string,
  provider: string,
  models: Iterable<string>,
): string {
  const others = stored.split("\n").filter((line) => line && !line.startsWith(`${provider}/`));
  return [...others, ...[...models].map((model) => hiddenKey(provider, model))].join("\n");
}

/** The report without these models of one provider, so each sum and chart leaves them out. */
export function withoutModels(
  report: TokenReport,
  provider: string,
  models: ReadonlySet<string>,
): TokenReport {
  if (models.size === 0) return report;
  return {
    ...report,
    buckets: report.buckets.filter(
      (bucket) => bucket.provider !== provider || !models.has(bucket.model),
    ),
  };
}
