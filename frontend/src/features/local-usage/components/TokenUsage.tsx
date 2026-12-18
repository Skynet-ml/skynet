"use client";

/*
 * The cost and token parts of one CLI's section on the Local usage page: the
 * figure, the chart, the share bars, the totals and the breakdown tables, and
 * the limit card. Ported from T3 Code's usage page
 * (apps/web/src/components/usage/), MIT License, Copyright (c) T3 Tools Inc.
 * T3 Code shows all providers in one view and switches cost, tokens and
 * limits with a toggle; here each CLI gets all of them at once.
 */

import { useRef, useState, type PointerEvent } from "react";

import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Gauge, TrendUp } from "@/shared/ui/icons";
import { ProgressBar } from "@/shared/ui/progress-bar";
import {
  areaPath,
  hoverIndex,
  ink,
  limitPace,
  linePath,
  niceScale,
  TICK_COUNT,
  valueToY,
  VIEW_HEIGHT,
  VIEW_WIDTH,
  type Pace,
} from "../lib/usage-chart";
import {
  formatDayShort,
  formatDuration,
  formatHourShort,
  formatPercent,
  formatTokens,
  formatUsd,
} from "../lib/usage-format";
import {
  sortModelsByTokens,
  tokenTypes,
  type ModelRow,
  type PeriodPoint,
  type ProviderUsage,
  type TokenReport,
} from "../lib/token-usage";

type Metric = "cost" | "tokens";

const PACE_KEYS: Record<Pace, MessageKey> = {
  ahead: "localUsage.pace.ahead",
  on: "localUsage.pace.on",
  under: "localUsage.pace.under",
};

/** A duration in the user's language, such as "2h 13m". */
export function durationText(ms: number): string {
  return formatDuration(ms, ({ form, days, hours, minutes }) =>
    msg(`localUsage.duration.${form}`, { days, hours, minutes }),
  );
}

/**
 * One limit window: how much is left, a bar in the CLI's color with a tick where an even
 * spend would be, the pace, and the time to the reset.
 */
export function LimitCard({
  label,
  usedPercent,
  resetsAt,
  windowMinutes,
  color,
  locale,
  now,
}: {
  label: string;
  usedPercent: number;
  resetsAt: string | null;
  windowMinutes: number | null;
  color: string;
  locale: string;
  now: number;
}) {
  const { remaining, elapsed, pace } = limitPace(usedPercent, resetsAt, windowMinutes, now);
  const reset = resetsAt === null ? Number.NaN : Date.parse(resetsAt);
  const resets = Number.isNaN(reset)
    ? null
    : reset <= now
      ? msg("localUsage.resetsNow")
      : msg("localUsage.resetsIn", { duration: durationText(reset - now) });
  const percent = new Intl.NumberFormat(locale, {
    style: "percent",
    maximumFractionDigits: 0,
  }).format(remaining / 100);
  const PaceIcon = pace === "on" ? Gauge : TrendUp;
  return (
    <div className="grid gap-x-4 gap-y-2 rounded-lg border border-border/60 p-4 @lg:grid-cols-[10rem_minmax(0,1fr)]">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">{label}</p>
        <p className="flex items-center gap-1.5 text-2xl font-semibold tabular-nums">
          {msg("localUsage.left", { percent })}
          {pace && (
            <PaceIcon
              className={cn(
                "size-4 shrink-0 text-muted-foreground",
                pace === "under" && "-scale-y-100",
                pace === "ahead" && "text-[var(--warning)]",
              )}
              aria-hidden="true"
            />
          )}
        </p>
      </div>
      <div className="flex min-w-0 flex-col justify-center gap-1.5">
        <ProgressBar value={remaining} color={color} className="h-2" aria-label={label}>
          {elapsed !== null && (
            <span
              aria-hidden="true"
              className="absolute inset-y-0 w-0.5 -translate-x-1/2 bg-foreground/70 rtl:translate-x-1/2"
              style={{ insetInlineStart: `clamp(3px, ${(1 - elapsed) * 100}%, calc(100% - 3px))` }}
            />
          )}
        </ProgressBar>
        <p className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
          {resets && <span>{resets}</span>}
          {pace && <span>{msg(PACE_KEYS[pace])}</span>}
        </p>
      </div>
    </div>
  );
}

/** The value of a point for the metric. */
function pick(point: PeriodPoint, metric: Metric): number {
  return metric === "cost" ? point.cost : point.tokens;
}

/** A metric value as text. */
function formatValue(value: number, metric: Metric, locale: string): string {
  return metric === "cost" ? formatUsd(value, locale) : formatTokens(value, locale);
}

/** The label of a period point: a short day, or an hour in the report's zone. */
function periodLabel(key: string, report: TokenReport, locale: string): string {
  return report.resolution === "hour"
    ? formatHourShort(key, report.time_zone, locale)
    : formatDayShort(key, locale);
}

/**
 * The smooth line chart of one metric over the period, with a light area under the line,
 * a y scale with round steps, and a tooltip under the pointer. A hidden table gives
 * screen readers the same figures.
 */
function UsageChart({
  usage,
  report,
  metric,
  color,
  name,
  title,
  locale,
  dimmed,
}: {
  usage: ProviderUsage;
  report: TokenReport;
  metric: Metric;
  color: string;
  name: string;
  title: string;
  locale: string;
  dimmed: boolean;
}) {
  const plot = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ index: number; x: number; y: number; width: number } | null>(
    null,
  );
  const values = usage.series.map((point) => pick(point, metric));
  const scale = niceScale(Math.max(0, ...values), TICK_COUNT, metric === "cost" ? 0.01 : 1);
  const count = values.length;
  const stepX = count < 2 ? 0 : VIEW_WIDTH / (count - 1);
  const line = linePath(
    values.map((value, index) => ({ x: index * stepX, y: valueToY(value, scale.max) })),
  );
  const labels = count === 0 ? [] : [...new Set([0, Math.floor(count / 2), count - 1])];
  const onMove = (event: PointerEvent<HTMLDivElement>) => {
    const box = plot.current?.getBoundingClientRect();
    if (!box || box.width === 0) return;
    const index = hoverIndex((event.clientX - box.left) / box.width, count);
    if (index === null) return;
    setHover({ index, x: event.clientX - box.left, y: event.clientY - box.top, width: box.width });
  };
  const point = hover ? usage.series[hover.index] : undefined;
  return (
    <figure className="flex min-w-0 flex-col gap-2">
      <figcaption className="text-sm font-medium">{title}</figcaption>
      {/* Time runs left to right in every language, as on a clock face or a calendar axis. */}
      <div
        dir="ltr"
        className={cn(
          "flex gap-2",
          dimmed && "opacity-40 transition-opacity motion-reduce:transition-none",
        )}
      >
        <div
          aria-hidden="true"
          className="relative h-48 w-14 shrink-0 text-end text-[11px] text-muted-foreground tabular-nums"
        >
          {scale.ticks.map((tick) => (
            <span
              key={tick}
              className="absolute end-0 -translate-y-1/2"
              style={{ top: `${(valueToY(tick, scale.max) / VIEW_HEIGHT) * 100}%` }}
            >
              {tick === 0 ? "0" : formatValue(tick, metric, locale)}
            </span>
          ))}
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div
            ref={plot}
            aria-hidden="true"
            className="relative h-48"
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
          >
            <svg
              viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
              preserveAspectRatio="none"
              className="size-full overflow-visible"
            >
              {scale.ticks.map((tick) => (
                <line
                  key={tick}
                  x1={0}
                  x2={VIEW_WIDTH}
                  y1={valueToY(tick, scale.max)}
                  y2={valueToY(tick, scale.max)}
                  className="text-border"
                  stroke="currentColor"
                  strokeWidth={1}
                  vectorEffect="non-scaling-stroke"
                />
              ))}
              {line && <path d={areaPath(line)} fill={color} fillOpacity={0.12} />}
              {line && (
                <path
                  d={line}
                  fill="none"
                  stroke={color}
                  strokeWidth={2}
                  vectorEffect="non-scaling-stroke"
                />
              )}
              {hover && (
                <line
                  x1={hover.index * stepX}
                  x2={hover.index * stepX}
                  y1={0}
                  y2={VIEW_HEIGHT}
                  className="text-muted-foreground"
                  stroke="currentColor"
                  strokeWidth={1}
                  vectorEffect="non-scaling-stroke"
                />
              )}
            </svg>
            {hover && point && (
              <div
                className="pointer-events-none absolute z-10 min-w-36 rounded-xl border border-border/50 bg-popover px-2.5 py-2 text-xs shadow-lg"
                style={{
                  top: Math.max(0, hover.y - 24),
                  ...(hover.x > hover.width / 2
                    ? { right: hover.width - hover.x + 12 }
                    : { left: hover.x + 12 }),
                }}
              >
                <p className="text-muted-foreground">{periodLabel(point.key, report, locale)}</p>
                <p className="mt-1 flex items-center justify-between gap-3">
                  <span className="flex items-center gap-1.5 text-muted-foreground">
                    <span className="size-2 rounded-full" style={{ background: color }} />
                    {name}
                  </span>
                  <span className="tabular-nums">
                    {formatValue(pick(point, metric), metric, locale)}
                  </span>
                </p>
              </div>
            )}
          </div>
          <div
            aria-hidden="true"
            className="relative h-4 text-[11px] uppercase text-muted-foreground"
          >
            {labels.map((index) => (
              <span
                key={index}
                className={cn(
                  "absolute whitespace-nowrap",
                  index === 0 ? "left-0" : index === count - 1 ? "right-0" : "-translate-x-1/2",
                )}
                style={
                  index === 0 || index === count - 1
                    ? undefined
                    : { left: `${(index / (count - 1)) * 100}%` }
                }
              >
                {periodLabel(usage.series[index]!.key, report, locale)}
              </span>
            ))}
          </div>
        </div>
      </div>
      <table className="sr-only">
        <caption>{title}</caption>
        <tbody>
          {usage.series.map((item) => (
            <tr key={item.key}>
              <th scope="row">{periodLabel(item.key, report, locale)}</th>
              <td>{formatValue(pick(item, metric), metric, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

interface Segment {
  key: MessageKey;
  value: number;
  color: string;
}

/** One bar split into parts, with a legend; it shows nothing when the whole is zero. */
function ShareBar({
  title,
  aside,
  segments,
  metric,
  locale,
}: {
  title: string;
  aside?: string;
  segments: Segment[];
  metric: Metric;
  locale: string;
}) {
  const shown = segments.filter((segment) => segment.value > 0);
  const total = shown.reduce((sum, segment) => sum + segment.value, 0);
  if (total <= 0) return null;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <h5 className="text-sm font-medium">{title}</h5>
        {aside && <span className="text-xs text-muted-foreground tabular-nums">{aside}</span>}
      </div>
      <div className="flex h-2 gap-0.5">
        {shown.map((segment) => (
          <span
            key={segment.key}
            className="min-w-1 first:rounded-s-full last:rounded-e-full"
            style={{ flex: `${segment.value / total} 1 0`, background: segment.color }}
            title={`${msg(segment.key)} · ${formatValue(segment.value, metric, locale)} · ${formatPercent(segment.value / total, locale)}`}
          />
        ))}
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {shown.map((segment) => (
          <li key={segment.key} className="flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className="size-2 rounded-sm"
              style={{ background: segment.color }}
            />
            <span className="text-muted-foreground">{msg(segment.key)}</span>
            <span className="tabular-nums">{formatValue(segment.value, metric, locale)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The models of the period, most used first, each with a bar in the CLI's color. */
function ModelTable({
  models,
  usage,
  metric,
  color,
  locale,
}: {
  models: ModelRow[];
  usage: ProviderUsage;
  metric: Metric;
  color: string;
  locale: string;
}) {
  const total = metric === "cost" ? usage.cost : usage.tokens;
  const peak = Math.max(0, ...models.map((row) => (metric === "cost" ? row.cost : row.tokens)));
  return (
    <table className="w-full text-sm">
      <caption className="mb-2 text-start text-sm font-medium">
        {msg("localUsage.breakdown.models")}
      </caption>
      <thead className="text-xs text-muted-foreground">
        <tr className="border-b border-border/60">
          <th scope="col" className="w-8 py-1.5 text-start font-normal">
            #
          </th>
          <th scope="col" className="py-1.5 text-start font-normal">
            {msg("localUsage.col.model")}
          </th>
          <th scope="col" className="py-1.5 text-end font-normal">
            {msg("localUsage.cost")}
          </th>
          <th scope="col" className="hidden py-1.5 text-end font-normal @sm:table-cell">
            {msg("localUsage.col.share")}
          </th>
          <th scope="col" className="py-1.5 text-end font-normal">
            {msg("localUsage.tokens")}
          </th>
        </tr>
      </thead>
      <tbody>
        {models.map((row, index) => {
          const value = metric === "cost" ? row.cost : row.tokens;
          const unknown = metric === "cost" && row.unpriced;
          return (
            <tr key={row.model} className="border-b border-border/40 last:border-0">
              <td className="py-2 align-top text-muted-foreground tabular-nums">{index + 1}</td>
              <td className="py-2">
                <span className="block truncate" dir="ltr">
                  {row.model}
                </span>
                <span
                  aria-hidden="true"
                  className="mt-1 block h-0.5 max-w-48 rounded-full"
                  style={{
                    width: `max(0.5rem, ${peak > 0 ? (value / peak) * 100 : 0}%)`,
                    background: color,
                  }}
                />
              </td>
              <td className="py-2 text-end align-top tabular-nums">
                {row.unpriced ? (
                  <span className="text-muted-foreground">{msg("localUsage.unpriced")}</span>
                ) : (
                  formatUsd(row.cost, locale)
                )}
              </td>
              <td className="hidden py-2 text-end align-top text-muted-foreground tabular-nums @sm:table-cell">
                {unknown || total <= 0 ? "" : formatPercent(value / total, locale)}
              </td>
              <td className="py-2 text-end align-top tabular-nums">
                {formatTokens(row.tokens, locale)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** One metric for one CLI: the figure, the chart, the share bars and the models. */
function MetricBlock({
  usage,
  report,
  metric,
  color,
  name,
  locale,
  loading,
}: {
  usage: ProviderUsage;
  report: TokenReport;
  metric: Metric;
  color: string;
  name: string;
  locale: string;
  loading: boolean;
}) {
  const hourly = report.resolution === "hour";
  const title = msg(
    metric === "cost"
      ? hourly
        ? "localUsage.chart.hourlyCost"
        : "localUsage.chart.dailyCost"
      : hourly
        ? "localUsage.chart.hourlyTokens"
        : "localUsage.chart.dailyTokens",
  );
  const types = tokenTypes(usage);
  const speed = usage.costBySpeed;
  return (
    <section className="flex flex-col gap-5">
      <h4 className="text-base font-medium">
        {msg(metric === "cost" ? "localUsage.cost" : "localUsage.tokens")}
      </h4>
      <div className="grid gap-6 @2xl:grid-cols-[minmax(0,12rem)_minmax(0,1fr)]">
        <div className="flex flex-col gap-1">
          <p className="text-4xl font-semibold tabular-nums">
            {formatValue(metric === "cost" ? usage.cost : usage.tokens, metric, locale)}
          </p>
          <p className="text-xs text-muted-foreground">
            {msg("localUsage.sessions", { count: usage.sessions })}
            {metric === "cost" && ` · ${msg("localUsage.apiEstimate")}`}
          </p>
          <p className="text-xs text-muted-foreground tabular-nums">
            {metric === "cost"
              ? msg("localUsage.tokenCount", { tokens: formatTokens(usage.tokens, locale) })
              : formatUsd(usage.cost, locale)}
          </p>
          {metric === "cost" && usage.unpricedShare > 0 && (
            <p className="text-xs text-muted-foreground">
              {msg("localUsage.unpricedNote", {
                percent: formatPercent(usage.unpricedShare, locale),
              })}
            </p>
          )}
        </div>
        <UsageChart
          usage={usage}
          report={report}
          metric={metric}
          color={color}
          name={name}
          title={title}
          locale={locale}
          dimmed={loading}
        />
      </div>
      <div className="grid gap-6 @2xl:grid-cols-2">
        {metric === "cost" ? (
          <>
            <ShareBar
              title={msg("localUsage.share.costByType")}
              metric="cost"
              locale={locale}
              segments={[
                { key: "localUsage.type.input", value: usage.costByType.input, color: ink(60) },
                {
                  key: "localUsage.type.cacheRead",
                  value: usage.costByType.cacheRead,
                  color: ink(30),
                },
                {
                  key: "localUsage.type.cacheWrite",
                  value: usage.costByType.cacheWrite,
                  color: ink(72),
                },
                { key: "localUsage.type.output", value: usage.costByType.output, color: ink(100) },
                // A cost the CLI reports as one sum has no split; a tiny one is rounding noise.
                {
                  key: "localUsage.type.other",
                  value: usage.costByType.other >= 0.005 ? usage.costByType.other : 0,
                  color: ink(44),
                },
              ]}
            />
            {speed.fast + speed.ultrafast > 0 && (
              <ShareBar
                title={msg("localUsage.share.costBySpeed")}
                aside={msg("localUsage.premium", { usd: formatUsd(speed.premium, locale) })}
                metric="cost"
                locale={locale}
                segments={[
                  { key: "localUsage.speed.standard", value: speed.standard, color: ink(34) },
                  { key: "localUsage.speed.fast", value: speed.fast, color: ink(66) },
                  { key: "localUsage.speed.ultrafast", value: speed.ultrafast, color: ink(100) },
                ]}
              />
            )}
          </>
        ) : (
          <ShareBar
            title={msg("localUsage.share.tokensByType")}
            metric="tokens"
            locale={locale}
            segments={[
              { key: "localUsage.type.input", value: types.input, color: ink(60) },
              { key: "localUsage.type.cacheRead", value: types.cacheRead, color: ink(30) },
              { key: "localUsage.type.cacheWrite", value: types.cacheWrite, color: ink(72) },
              { key: "localUsage.type.thinking", value: types.thinking, color: ink(44) },
              {
                key: types.thinking > 0 ? "localUsage.type.otherOutput" : "localUsage.type.output",
                value: types.output,
                color: ink(100),
              },
            ]}
          />
        )}
      </div>
      <ModelTable
        models={metric === "cost" ? usage.models : sortModelsByTokens(usage.models)}
        usage={usage}
        metric={metric}
        color={color}
        locale={locale}
      />
    </section>
  );
}

/** The days or hours of the period that had use, newest first. */
function TimeTable({
  usage,
  report,
  locale,
}: {
  usage: ProviderUsage;
  report: TokenReport;
  locale: string;
}) {
  const rows = usage.series.filter((point) => point.tokens > 0 || point.cost > 0).reverse();
  const hourly = report.resolution === "hour";
  return (
    <div
      role="region"
      tabIndex={0}
      aria-label={msg(hourly ? "localUsage.breakdown.hours" : "localUsage.breakdown.days")}
      className="max-h-72 overflow-auto rounded-md focus-visible:outline-2 focus-visible:outline-ring"
    >
      <table className="w-full text-sm">
        <caption className="mb-2 text-start text-sm font-medium">
          {msg(hourly ? "localUsage.breakdown.hours" : "localUsage.breakdown.days")}
        </caption>
        <thead className="sticky top-0 bg-background text-xs text-muted-foreground">
          <tr className="border-b border-border/60">
            <th scope="col" className="py-1.5 text-start font-normal">
              {msg(hourly ? "localUsage.col.hour" : "localUsage.col.day")}
            </th>
            <th scope="col" className="py-1.5 text-end font-normal">
              {msg("localUsage.cost")}
            </th>
            <th scope="col" className="py-1.5 text-end font-normal">
              {msg("localUsage.tokens")}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((point) => (
            <tr key={point.key} className="border-b border-border/40 last:border-0">
              <th scope="row" className="py-1.5 text-start font-normal">
                {periodLabel(point.key, report, locale)}
              </th>
              <td className="py-1.5 text-end tabular-nums">{formatUsd(point.cost, locale)}</td>
              <td className="py-1.5 text-end tabular-nums">{formatTokens(point.tokens, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * The cost and token parts of one CLI's section. With no record in the period it says so;
 * the CLI may still have limits above.
 */
export function TokenUsageBlocks({
  usage,
  report,
  color,
  name,
  locale,
  loading,
}: {
  usage: ProviderUsage | null;
  report: TokenReport;
  color: string;
  name: string;
  locale: string;
  loading: boolean;
}) {
  if (!usage) return <p className="text-sm text-muted-foreground">{msg("localUsage.empty")}</p>;
  const totals: Array<{ key: MessageKey; value: string }> = [
    { key: "localUsage.totals.processed", value: formatTokens(usage.tokens, locale) },
    { key: "localUsage.totals.cached", value: formatTokens(usage.cached, locale) },
    { key: "localUsage.totals.uncached", value: formatTokens(usage.uncached, locale) },
    { key: "localUsage.totals.output", value: formatTokens(usage.output, locale) },
    { key: "localUsage.totals.savings", value: formatUsd(usage.cacheSavings, locale) },
  ];
  return (
    <div className="flex flex-col gap-8" aria-busy={loading}>
      <MetricBlock
        usage={usage}
        report={report}
        metric="cost"
        color={color}
        name={name}
        locale={locale}
        loading={loading}
      />
      <MetricBlock
        usage={usage}
        report={report}
        metric="tokens"
        color={color}
        name={name}
        locale={locale}
        loading={loading}
      />
      <section className="flex flex-col gap-3">
        <h4 className="text-base font-medium">{msg("localUsage.totals")}</h4>
        <dl className="grid grid-cols-2 gap-4 @2xl:grid-cols-5">
          {totals.map((item) => (
            <div key={item.key} className="flex flex-col gap-0.5">
              <dt className="text-xs text-muted-foreground">{msg(item.key)}</dt>
              <dd className="text-base font-medium tabular-nums">{item.value}</dd>
            </div>
          ))}
        </dl>
      </section>
      <TimeTable usage={usage} report={report} locale={locale} />
    </div>
  );
}
