"use client";

/*
 * The cost and token parts of the selected CLI on the Local usage page, under
 * its limits: the two totals, one timeline that switches between cost and tokens, the share bars,
 * the models and the cache totals. Ported from T3 Code's usage page
 * (apps/web/src/components/usage/), MIT License, Copyright (c) T3 Tools Inc.
 * T3 Code switches cost, tokens and limits with a toggle; here the selected
 * CLI shows all of them at once.
 */

import { useRef, useState, type PointerEvent } from "react";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone styles and
// theme, and the stylesheet import would break the node tests that load this file.
import Skeleton from "react-loading-skeleton";

import { useCommandKey } from "@/shared/hooks/use-command-key";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { EmptyState } from "@/shared/ui/empty-state";
import { ColumnHeader } from "@/shared/ui/excel-filter";
import { ChartBar, ChartLineUp, type Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { AnimatedNumber } from "@/shared/ui/motion";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { Segmented } from "@/shared/ui/segmented";
import {
  SETTINGS_ICON_CLASS,
  SETTINGS_TITLE_CLASS,
  SettingsHeading,
} from "@/shared/ui/settings-row";
import {
  ink,
  linePath,
  niceScale,
  PLOT_TOP,
  TICK_COUNT,
  valueToY,
  VIEW_HEIGHT,
  VIEW_WIDTH,
} from "../lib/usage-chart";
import {
  formatDayShort,
  formatHourShort,
  formatPercent,
  formatTokens,
  formatUsd,
} from "../lib/usage-format";
import {
  hiddenModels,
  providerUsage,
  tokenTypes,
  withHiddenModels,
  withoutModels,
  type ProviderUsage,
  type TokenReport,
} from "../lib/token-usage";
import { EmptyUsageBones } from "./EmptyUsageBones";

type Metric = "cost" | "tokens";

/** How the figures of the old period dim while the new one loads. */
const DIM_CLASS = "transition-opacity duration-200 ease-out motion-reduce:transition-none";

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
 * The timeline of the period, for one metric at a time: the cost as a smooth line, or the tokens
 * as one bar for each day or hour. Its switch picks the metric for the whole section. A tooltip
 * under the pointer gives both figures, and a hidden table gives screen readers the same.
 */
function Timeline({
  usage,
  report,
  color,
  name,
  locale,
  metric,
  setMetric,
}: {
  usage: ProviderUsage;
  report: TokenReport;
  color: string;
  name: string;
  locale: string;
  metric: Metric;
  setMetric: (metric: Metric) => void;
}) {
  const plot = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ index: number; x: number; y: number; width: number } | null>(
    null,
  );
  const series = usage.series;
  const count = series.length;
  const valueOf = (point: (typeof series)[number]) =>
    metric === "cost" ? point.cost : point.tokens;
  const scale = niceScale(
    Math.max(0, ...series.map(valueOf)),
    TICK_COUNT,
    metric === "cost" ? 0.01 : 1,
  );
  const band = count === 0 ? 0 : VIEW_WIDTH / count;
  const centerX = (index: number) => index * band + band / 2;
  const line =
    metric === "cost"
      ? linePath(
          series.map((point, index) => ({ x: centerX(index), y: valueToY(point.cost, scale.max) })),
        )
      : null;
  const top = (y: number) => `${(y / VIEW_HEIGHT) * 100}%`;
  const labels = count === 0 ? [] : [...new Set([0, Math.floor(count / 2), count - 1])];
  const title = msg(
    report.resolution === "hour" ? "localUsage.chart.hourly" : "localUsage.chart.daily",
  );
  const period = `${report.since_day}:${report.until_day}:${report.resolution}`;
  // A new period or metric remounts the marks, so the bars grow and the line draws again.
  const view = `${period}:${metric}`;
  const onMove = (event: PointerEvent<HTMLDivElement>) => {
    const box = plot.current?.getBoundingClientRect();
    if (!box || box.width === 0 || count === 0) return;
    const fraction = (event.clientX - box.left) / box.width;
    const index = Math.min(count - 1, Math.max(0, Math.floor(fraction * count)));
    setHover({ index, x: event.clientX - box.left, y: event.clientY - box.top, width: box.width });
  };
  const point = hover ? series[hover.index] : undefined;
  const costLabel = msg("localUsage.cost");
  const tokensLabel = msg("localUsage.tokens");
  return (
    <figure className="flex min-w-0 flex-col gap-3">
      <figcaption className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <span key={title} className="usage-swap text-sm font-medium">
          {title}
        </span>
        <Segmented
          size="sm"
          label={title}
          value={metric}
          onChange={setMetric}
          segmentClassName="px-3"
          options={[
            { value: "cost", label: costLabel, icon: <ChartLineUp className="size-3.5" /> },
            { value: "tokens", label: tokensLabel, icon: <ChartBar className="size-3.5" /> },
          ]}
        />
      </figcaption>
      {/* Time runs left to right in every language, as on a clock face or a calendar axis. */}
      <div dir="ltr" className="flex gap-3">
        <div
          aria-hidden="true"
          className="relative h-52 w-12 shrink-0 text-end text-[11px] text-muted-foreground tabular-nums"
        >
          {scale.ticks.map((tick) => (
            <span
              key={`${metric}:${tick}`}
              className="usage-swap absolute end-0 -translate-y-1/2"
              style={{ top: top(valueToY(tick, scale.max)) }}
            >
              <bdi>{tick === 0 ? "0" : formatValue(tick, metric, locale)}</bdi>
            </span>
          ))}
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div
            ref={plot}
            aria-hidden="true"
            className="relative h-52"
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
          >
            {scale.ticks.map((tick) => (
              <span
                key={tick}
                className="absolute inset-x-0 h-px bg-border/70"
                style={{ top: top(valueToY(tick, scale.max)) }}
              />
            ))}
            {metric === "tokens" && (
              <div key={view} className="absolute inset-0 flex items-end">
                {series.map((item, index) => {
                  const height =
                    scale.max === 0
                      ? 0
                      : (item.tokens / scale.max) * (1 - PLOT_TOP / VIEW_HEIGHT) * 100;
                  const lit = hover === null || hover.index === index;
                  return (
                    <div
                      key={item.key}
                      className="flex h-full min-w-0 flex-1 items-end justify-center"
                    >
                      <span
                        className="usage-bar-grow block w-[64%] max-w-6 transition-[background-color] duration-150 ease-out"
                        style={{
                          height: `${height}%`,
                          minHeight: item.tokens > 0 ? 2 : 0,
                          background: `color-mix(in oklab, ${color} ${lit && hover ? 80 : lit ? 56 : 22}%, transparent)`,
                          animationDelay: `${Math.min(index * 14, 360)}ms`,
                        }}
                      />
                    </div>
                  );
                })}
              </div>
            )}
            <svg
              key={`line:${view}`}
              viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
              preserveAspectRatio="none"
              className="usage-chart-draw pointer-events-none absolute inset-0 size-full overflow-visible"
            >
              {line && (
                <path
                  d={line}
                  fill="none"
                  stroke={color}
                  strokeWidth={2}
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                />
              )}
            </svg>
            {hover && point && (
              <>
                <span
                  className="pointer-events-none absolute inset-y-0 w-px bg-foreground/25"
                  style={{ left: `${(centerX(hover.index) / VIEW_WIDTH) * 100}%` }}
                />
                {line && (
                  <span
                    className="pointer-events-none absolute size-2.5 -translate-x-1/2 -translate-y-1/2 border-2 border-background"
                    style={{
                      left: `${(centerX(hover.index) / VIEW_WIDTH) * 100}%`,
                      top: top(valueToY(point.cost, scale.max)),
                      background: color,
                    }}
                  />
                )}
                <div
                  dir={getActiveDir()}
                  className="pointer-events-none absolute z-10 min-w-40 rounded-xl border border-border/50 bg-popover px-2.5 py-2 text-xs shadow-lg"
                  style={{
                    top: Math.max(0, hover.y - 24),
                    ...(hover.x > hover.width / 2
                      ? { right: hover.width - hover.x + 12 }
                      : { left: hover.x + 12 }),
                  }}
                >
                  <p className="flex items-center justify-between gap-3 text-muted-foreground">
                    <span>{periodLabel(point.key, report, locale)}</span>
                    <span>{name}</span>
                  </p>
                  <p className="mt-1.5 flex items-center justify-between gap-3">
                    <span className="flex items-center gap-1.5 text-muted-foreground">
                      <ChartLineUp className="size-3" />
                      {costLabel}
                    </span>
                    <span className={cn("tabular-nums", metric === "cost" && "font-medium")}>
                      {formatUsd(point.cost, locale)}
                    </span>
                  </p>
                  <p className="mt-1 flex items-center justify-between gap-3">
                    <span className="flex items-center gap-1.5 text-muted-foreground">
                      <ChartBar className="size-3" />
                      {tokensLabel}
                    </span>
                    <span className={cn("tabular-nums", metric === "tokens" && "font-medium")}>
                      {formatTokens(point.tokens, locale)}
                    </span>
                  </p>
                </div>
              </>
            )}
          </div>
          <div
            aria-hidden="true"
            className="relative h-4 text-[11px] uppercase text-muted-foreground"
          >
            {labels.map((index) => {
              // The box runs from the nearer plot edge to the same distance past the point, so the
              // label centers on the point. The box is never narrower than its label, so a label
              // that does not fit stops at the edge.
              const center = (centerX(index) / VIEW_WIDTH) * 100;
              return (
                <span
                  key={`${period}:${index}`}
                  className={cn(
                    "usage-swap absolute min-w-max whitespace-nowrap text-center",
                    center <= 50 ? "left-0" : "right-0",
                  )}
                  style={{ width: `${2 * Math.min(center, 100 - center)}%` }}
                >
                  {periodLabel(series[index]!.key, report, locale)}
                </span>
              );
            })}
          </div>
        </div>
      </div>
      <table className="sr-only">
        <caption>{title}</caption>
        <thead>
          <tr>
            <td />
            <th scope="col">{costLabel}</th>
            <th scope="col">{tokensLabel}</th>
          </tr>
        </thead>
        <tbody>
          {series.map((item) => (
            <tr key={item.key}>
              <th scope="row">{periodLabel(item.key, report, locale)}</th>
              <td>{formatUsd(item.cost, locale)}</td>
              <td>{formatTokens(item.tokens, locale)}</td>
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
  segments,
  metric,
  locale,
}: {
  title: string;
  segments: Segment[];
  metric: Metric;
  locale: string;
}) {
  const shown = segments.filter((segment) => segment.value > 0);
  const total = shown.reduce((sum, segment) => sum + segment.value, 0);
  if (total <= 0) return null;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <p role="heading" aria-level={3} className={SETTINGS_TITLE_CLASS}>
        {title}
      </p>
      <div className="flex h-2 gap-0.5">
        {shown.map((segment) => (
          <span
            key={segment.key}
            className="min-w-1 transition-[flex-grow] duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none"
            style={{ flex: `${segment.value / total} 1 0`, background: segment.color }}
            title={`${msg(segment.key)} · ${formatValue(segment.value, metric, locale)} · ${formatPercent(segment.value / total, locale)}`}
          />
        ))}
      </div>
      <ul className="flex flex-wrap justify-center gap-x-4 gap-y-1 text-xs">
        {shown.map((segment) => (
          <li key={segment.key} className="usage-swap flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className="size-2 rounded-sm"
              style={{ background: segment.color }}
            />
            <span className="text-muted-foreground">{msg(segment.key)}</span>
            <span className="tabular-nums">
              <AnimatedNumber
                value={segment.value}
                format={(value) => formatValue(value, metric, locale)}
              />
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The models of the period, most used first: their cost, a bar of their share, and their tokens.
 * The share is of the cost; with no priced record it is of the tokens. The filter of the model
 * column has every model of the period in `all`, also the hidden ones.
 */
function ModelTable({
  usage,
  all,
  hidden,
  onHide,
  color,
  locale,
}: {
  usage: ProviderUsage;
  all: string[];
  hidden: ReadonlySet<string>;
  onHide: (models: Set<string>) => void;
  color: string;
  locale: string;
}) {
  const [openFilter, setOpenFilter] = useState<string | null>(null);
  const isHidden = all.some((model) => hidden.has(model));
  const byCost = usage.cost > 0;
  const total = byCost ? usage.cost : usage.tokens;
  return (
    <table className="no-copy-underline w-full text-sm">
      <caption className="mb-2 text-start text-sm font-medium">
        {msg("localUsage.breakdown.models")}
      </caption>
      <thead className="text-xs text-muted-foreground">
        <tr className="border-b border-border/60">
          <th scope="col" className="w-8 py-1.5 pe-3 text-start font-normal">
            #
          </th>
          {all.length > 1 ? (
            <ColumnHeader
              label={msg("localUsage.col.model")}
              sortKey="model"
              currentSort=""
              sortDir="asc"
              align="start"
              filterCol="model"
              filterOptions={all.map((model) => ({ value: model, label: model }))}
              filters={{ model: new Set(isHidden ? all.filter((m) => !hidden.has(m)) : []) }}
              onFilter={(_, kept) =>
                onHide(new Set(kept.size === 0 ? [] : all.filter((model) => !kept.has(model))))
              }
              openFilter={openFilter}
              setOpenFilter={setOpenFilter}
            />
          ) : (
            <th scope="col" className="py-1.5 text-start font-normal">
              {msg("localUsage.col.model")}
            </th>
          )}
          <th scope="col" className="py-1.5 ps-4 text-end font-normal">
            {msg("localUsage.cost")}
          </th>
          <th scope="col" className="hidden py-1.5 ps-4 text-start font-normal @lg:table-cell">
            {msg("localUsage.col.share")}
          </th>
          <th scope="col" className="py-1.5 ps-4 text-end font-normal">
            {msg("localUsage.tokens")}
          </th>
        </tr>
      </thead>
      <tbody>
        {usage.models.map((row, index) => {
          const value = byCost ? row.cost : row.tokens;
          const share = (byCost && row.unpriced) || total <= 0 ? null : value / total;
          return (
            <tr
              key={row.model}
              className="usage-swap border-b border-border/40 transition-colors duration-150 last:border-0 hover:bg-muted/40 [&>td:last-child]:ps-4 [&>td:last-child]:whitespace-nowrap"
            >
              <td className="py-2 pe-3 align-middle text-muted-foreground tabular-nums">
                {index + 1}
              </td>
              <td className="py-2 @max-xl:w-full @max-xl:max-w-0">
                <span className="flex min-w-0 items-center gap-2">
                  <ProviderLogo slug={modelLogoSlug(row.model)} size={16} />
                  <span className="truncate" dir="ltr">
                    {row.model}
                  </span>
                </span>
              </td>
              <td className="py-2 ps-4 text-end align-middle whitespace-nowrap tabular-nums">
                {row.unpriced ? (
                  <span className="text-muted-foreground">{msg("localUsage.unpriced")}</span>
                ) : (
                  <AnimatedNumber value={row.cost} format={(value) => formatUsd(value, locale)} />
                )}
              </td>
              <td className="hidden py-2 ps-4 align-middle @lg:table-cell">
                {share !== null && (
                  <span className="flex items-center gap-2">
                    <span className="h-1.5 w-16 overflow-hidden bg-muted">
                      <span
                        className="block h-full transition-[width] duration-500 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none"
                        style={{ width: `${Math.max(share * 100, 2)}%`, background: color }}
                      />
                    </span>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      <AnimatedNumber
                        value={share}
                        format={(value) => formatPercent(value, locale)}
                      />
                    </span>
                  </span>
                )}
              </td>
              <td className="py-2 text-end align-middle tabular-nums">
                <AnimatedNumber
                  value={row.tokens}
                  format={(value) => formatTokens(value, locale)}
                />
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/**
 * The first-read placeholder of `TokenUsageBlocks`: the same blocks, gaps, columns and line
 * heights, so the page does not jump when the figures arrive. `models` is the number of model
 * rows; 0 stands for a period with no use, which shows only the empty state.
 */
export function TokenUsageSkeleton({
  label,
  name,
  models = 3,
}: {
  label: string;
  /** The provider name in the text of the empty state. */
  name: string;
  models?: number;
}) {
  if (models === 0)
    return (
      <div role="status">
        <span className="sr-only">{label}</span>
        <EmptyUsageBones
          title={msg("localUsage.empty")}
          description={msg("localUsage.emptyBody", { cli: name })}
        />
      </div>
    );
  return (
    <div role="status" className="@container">
      <span className="sr-only">{label}</span>
      <div aria-hidden="true" className="flex flex-col gap-10">
        <div className="grid gap-x-2 gap-y-3 @md:grid-cols-2">
          {[0, 1].map((figure) => (
            <div
              key={figure}
              className="flex items-center justify-between gap-4 border-b border-border/40 pb-3 @md:first:pe-6"
            >
              <div className="h-5">
                <Skeleton width={96} height={14} />
              </div>
              <Skeleton width={56} height={14} containerClassName="flex h-5 items-center" />
            </div>
          ))}
        </div>
        <div className="flex flex-col gap-3">
          {/* The height of the Cost and Tokens switch: a touch target below lg and on touch screens. */}
          <div className="flex h-[48px] items-center justify-between gap-4 lg:h-7 any-pointer-coarse:h-[48px]">
            <Skeleton width={112} height={14} />
            <Skeleton
              width={144}
              className="h-[48px] lg:h-7 any-pointer-coarse:h-[48px]"
              containerClassName="flex"
            />
          </div>
          {/* The plot (h-52), its gap and the line of dates under it (h-4). */}
          <div className="h-[14.375rem]">
            <Skeleton height="100%" />
          </div>
        </div>
        <div className="flex flex-col gap-2">
          <div className="h-5">
            <Skeleton width={112} height={14} />
          </div>
          <div className="h-2">
            <Skeleton height={8} borderRadius={0} containerClassName="flex" />
          </div>
          <div className="flex h-4 justify-center">
            <Skeleton width={240} height={12} />
          </div>
        </div>
        <div>
          <div className="mb-2 h-5">
            <Skeleton width={64} height={14} />
          </div>
          <div className="h-[calc(1.75rem+1px)] border-b border-border/60 py-1.5">
            <Skeleton height={12} />
          </div>
          {Array.from({ length: models }, (_, row) => (
            <div
              key={row}
              className="h-[calc(2.25rem+1px)] border-b border-border/40 py-2 last:border-0"
            >
              <Skeleton height={16} />
            </div>
          ))}
        </div>
        <div className="flex flex-col gap-3">
          <div className="h-5">
            <Skeleton width={64} height={14} />
          </div>
          <div className="grid grid-cols-2 gap-x-2 gap-y-3 @2xl:grid-cols-4">
            {[0, 1, 2, 3].map((tile) => (
              <div key={tile} className="flex min-w-0 flex-col gap-1.5 odd:pe-4 @2xl:not-last:pe-4">
                <div className="h-4">
                  <Skeleton width="50%" height={12} />
                </div>
                <div className="flex flex-col gap-3">
                  <div className="h-7">
                    <Skeleton width="70%" height={24} />
                  </div>
                  <div className="h-4">
                    <Skeleton height={4} borderRadius={0} />
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * The cost and token parts of one CLI's section: the two totals, the timeline, the split by
 * type for the timeline's metric, the models and the cache totals. With no record in the period it says so;
 * the CLI may still have limits above.
 */
export function TokenUsageBlocks({
  usage: whole,
  report: everything,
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
  const [metric, setMetric] = useState<Metric>("cost");
  useCommandKey("usage.cost", () => setMetric("cost"), true, true);
  useCommandKey("usage.tokens", () => setMetric("tokens"), true, true);
  const { usageHiddenModels } = useDevicePrefs();
  const provider = whole?.provider ?? "";
  const hidden = hiddenModels(usageHiddenModels, provider);
  const report = withoutModels(everything, provider, hidden);
  const usage = report === everything ? whole : providerUsage(report, provider);
  // A model with no use in this period keeps its own choice.
  const all = whole?.models.map(({ model }) => model) ?? [];
  const hide = (models: Set<string>) =>
    setDevicePrefs({
      usageHiddenModels: withHiddenModels(usageHiddenModels, provider, [
        ...[...hidden].filter((model) => !all.includes(model)),
        ...models,
      ]),
    });
  const hiddenHere = all.filter((model) => hidden.has(model)).length;
  if (whole && !usage)
    return (
      <EmptyState
        icon={ChartBar}
        iconWrap="tile"
        title={msg("localUsage.filter.allHidden")}
        action={{ label: msg("localUsage.filter.showAll"), onClick: () => hide(new Set()) }}
      />
    );
  if (!usage)
    return (
      <div className={cn(DIM_CLASS, loading && "opacity-50")} aria-busy={loading}>
        <EmptyState
          icon={ChartBar}
          iconWrap="tile"
          title={msg("localUsage.empty")}
          description={msg("localUsage.emptyBody", { cli: name })}
        />
      </div>
    );
  const usd = (value: number) => formatUsd(value, locale);
  const tokens = (value: number) => formatTokens(value, locale);
  // The same icons as the chart's Cost and Tokens switch.
  const figures: Array<{
    key: MessageKey;
    value: number;
    format: (value: number) => string;
    icon: Icon;
  }> = [
    { key: "localUsage.cost", value: usage.cost, format: usd, icon: ChartLineUp },
    { key: "localUsage.tokens", value: usage.tokens, format: tokens, icon: ChartBar },
  ];
  const tokenTotal = usage.cached + usage.uncached + usage.output;
  const fullPrice = usage.cost + usage.cacheSavings;
  // Each token tile's meter is its share of cached input, uncached input and output tokens (cache
  // writes are left out); the savings meter is the share of the full, uncached price that the
  // cache saved.
  const totals: Array<{
    key: MessageKey;
    value: number;
    format: (value: number) => string;
    share: number;
  }> = [
    {
      key: "localUsage.totals.cached",
      value: usage.cached,
      format: tokens,
      share: tokenTotal ? usage.cached / tokenTotal : 0,
    },
    {
      key: "localUsage.totals.uncached",
      value: usage.uncached,
      format: tokens,
      share: tokenTotal ? usage.uncached / tokenTotal : 0,
    },
    {
      key: "localUsage.totals.output",
      value: usage.output,
      format: tokens,
      share: tokenTotal ? usage.output / tokenTotal : 0,
    },
    {
      key: "localUsage.totals.savings",
      value: usage.cacheSavings,
      format: usd,
      share: fullPrice ? usage.cacheSavings / fullPrice : 0,
    },
  ];
  const types = tokenTypes(usage);
  return (
    // The old period dims while the new one loads; then its figures roll to the new values.
    // The panel is narrower than the window, so the @sm/@md/@2xl columns follow this box.
    <div
      className={cn("@container flex flex-col gap-10", DIM_CLASS, loading && "opacity-50")}
      aria-busy={loading}
    >
      <div className="flex flex-col gap-2">
        <dl className="grid gap-x-2 gap-y-3 @md:grid-cols-2">
          {figures.map(({ key, value, format, icon: FigureIcon }) => (
            <div
              key={key}
              className="flex items-center justify-between gap-4 border-b border-border/40 pb-3 @md:first:pe-6"
            >
              <dt className={cn("flex min-w-0 items-center gap-3", SETTINGS_TITLE_CLASS)}>
                <FigureIcon aria-hidden="true" className={SETTINGS_ICON_CLASS} />
                {msg(key)}
              </dt>
              <dd className="text-sm font-medium tabular-nums text-foreground">
                <AnimatedNumber value={value} format={format} />
              </dd>
            </div>
          ))}
        </dl>
        {hiddenHere > 0 && (
          <p className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
            {msg("localUsage.filter.hidden", { count: hiddenHere })}
            <Button size="xs" variant="link" onClick={() => hide(new Set())}>
              {msg("localUsage.filter.showAll")}
            </Button>
          </p>
        )}
        {usage.unpricedShare > 0 && (
          <p className="text-xs text-muted-foreground">
            {msg("localUsage.unpricedNote", {
              percent: formatPercent(usage.unpricedShare, locale),
            })}
          </p>
        )}
      </div>
      <Timeline
        usage={usage}
        report={report}
        color={color}
        name={name}
        locale={locale}
        metric={metric}
        setMetric={setMetric}
      />
      <div>
        {/* The timeline's switch also picks this split; the key remounts it so it swaps in. */}
        {metric === "cost" ? (
          <ShareBar
            key="cost"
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
        ) : (
          <ShareBar
            key="tokens"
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
        usage={usage}
        all={all}
        hidden={hidden}
        onHide={hide}
        color={color}
        locale={locale}
      />
      <section className="flex flex-col gap-3">
        <SettingsHeading>{msg("localUsage.totals")}</SettingsHeading>
        <dl className="grid grid-cols-2 gap-x-2 gap-y-3 @2xl:grid-cols-4">
          {totals.map(({ key, value, format, share }, index) => (
            // The label leads the tile; the figure carries the weight; the meter and its
            // percent close it, so the bar's share is readable, not only seen.
            <div
              key={key}
              className="usage-swap flex min-w-0 flex-col gap-1.5 odd:pe-4 @2xl:not-last:pe-4"
              style={{ animationDelay: `${index * 40}ms` }}
            >
              <dt className="truncate text-xs font-medium text-muted-foreground">{msg(key)}</dt>
              {/* A dl group holds only dt and dd, so the meter sits inside the dd. */}
              <dd className="flex flex-col gap-3">
                <span className="text-xl font-semibold tracking-tight tabular-nums">
                  <AnimatedNumber value={value} format={format} />
                </span>
                <span className="flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className="h-1 flex-1 overflow-hidden bg-muted"
                  >
                    <span
                      className="block h-full transition-[width] duration-700 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none"
                      style={{ width: `${Math.min(1, share) * 100}%`, background: color }}
                    />
                  </span>
                  <span className="text-[11px] tabular-nums text-muted-foreground">
                    {formatPercent(Math.min(1, share), locale)}
                  </span>
                </span>
              </dd>
            </div>
          ))}
        </dl>
      </section>
    </div>
  );
}
