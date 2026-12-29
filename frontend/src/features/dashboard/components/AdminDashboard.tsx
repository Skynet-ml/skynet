"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { formatCentsUsd } from "@/features/billing";
import { ApiError, getAdminDashboard, type AdminDashboardResponse } from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { shareText } from "@/shared/lib/formatters";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { HelpTip } from "@/shared/ui/help-tip";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { ChartSkeleton, SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Ghost, Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { AnimatedNumber } from "@/shared/ui/motion";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Segmented } from "@/shared/ui/segmented";
import { STATUS_COLORS } from "../constants";
import {
  ADMIN_RANGES,
  failureRows,
  growthSeries,
  runSeries,
  successRate,
  type AdminRange,
  type FailureRow,
} from "../lib/admin-dashboard";
import { DailyLines, StackedTimeline, type DailySeries } from "./AnalyticsCharts";
import { formatCount, heightWithLegend, KpiCard } from "./AnalyticsParts";
import { AnalyticsSection } from "./AnalyticsSection";
import { SortableTable } from "@/shared/ui/sortable-table";

type LoadState<T> =
  | { kind: "loading" }
  | { kind: "forbidden" }
  | { kind: "error" }
  | { kind: "ready"; data: T };

function stateFromError<T>(err: unknown): LoadState<T> {
  return err instanceof ApiError && err.status === 403 ? { kind: "forbidden" } : { kind: "error" };
}

/** Days are UTC calendar dates, so format them in UTC to avoid a one-day shift. */
function formatDay(day: string): string {
  const date = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return day;
  return date.toLocaleDateString(getActiveIntlLocale(), {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

function formatMoney(cents: number): string {
  return formatCentsUsd(cents, getActiveIntlLocale());
}

/** A KPI label with its definition on hover. */
function Defined({ label, help }: { label: string; help: string }) {
  return (
    <HelpTip text={help}>
      <span>{label}</span>
    </HelpTip>
  );
}

/** A panel heading with a one-line definition under it; compact moves the definition to hover. */
function PanelIntro({ title, help, compact }: { title: string; help: string; compact: boolean }) {
  if (compact) {
    return (
      <div className="mb-2">
        <HelpTip text={help}>
          <PanelHeading className="mb-0">{title}</PanelHeading>
        </HelpTip>
      </div>
    );
  }
  return (
    <div className="mb-3">
      <PanelHeading className="mb-1">{title}</PanelHeading>
      <p className="text-xs text-muted-foreground">{help}</p>
    </div>
  );
}

/** Chart height in px: small charts in the compact view, full size otherwise. */
function chartHeight(compact: boolean): number {
  return compact ? 140 : 220;
}

function growthLines(): readonly DailySeries[] {
  return [
    { key: "signups", label: msg("dashboard.admin.kpi.signups"), color: "var(--color-chart-3)" },
    {
      key: "activated",
      label: msg("dashboard.admin.kpi.activated"),
      color: "var(--status-success)",
    },
    {
      key: "active_users",
      label: msg("dashboard.admin.kpi.active"),
      color: "var(--color-chart-5)",
    },
  ];
}

const KPI_LABELS = [
  "dashboard.admin.kpi.signups",
  "dashboard.admin.kpi.activated",
  "dashboard.admin.kpi.active",
  "dashboard.admin.kpi.runs",
  "dashboard.admin.kpi.revenue",
] as const;
// The loaded card of these has a second line, so its bone has one too.
const KPI_WITH_DETAIL = new Set<string>([
  "dashboard.admin.kpi.runs",
  "dashboard.admin.kpi.revenue",
]);

const DEFAULT_RANGE: AdminRange = 30;
const FAILURES_LAYOUT_KEY = "admin-dashboard:failures";
const EVENTS_LAYOUT_KEY = "admin-dashboard:events";

function FailuresTable({ rows }: { rows: FailureRow[] }) {
  return (
    <SortableTable
      rows={rows}
      rowKey={(row) => row.id}
      exportName="failure-reasons"
      initialSort="count"
      initialDir="desc"
      columns={[
        {
          key: "stage",
          label: msg("dashboard.admin.col.stage"),
          width: 120,
          filter: true,
        },
        {
          key: "error",
          label: msg("dashboard.admin.col.error"),
          width: 180,
          dir: "ltr",
          filter: true,
          render: (row) => row.error || "—",
        },
        {
          key: "count",
          label: msg("dashboard.admin.col.failures"),
          width: 90,
          render: (row) => formatCount(row.count),
        },
        {
          key: "share",
          label: msg("dashboard.admin.col.share"),
          width: 80,
          render: (row) => `${shareText(row.exactShare)}%`,
        },
      ]}
    />
  );
}

type EventRow = { id: string; name: string; count: number; users: number };

function EventsTable({ rows }: { rows: EventRow[] }) {
  return (
    <SortableTable
      rows={rows}
      rowKey={(row) => row.id}
      exportName="product-events"
      initialSort="count"
      initialDir="desc"
      columns={[
        {
          key: "name",
          label: msg("dashboard.admin.col.event"),
          width: 200,
          dir: "ltr",
          className: "font-mono text-xs",
        },
        {
          key: "count",
          label: msg("dashboard.admin.col.events"),
          width: 90,
          render: (row) => formatCount(row.count),
        },
        {
          key: "users",
          label: msg("dashboard.admin.col.users"),
          width: 90,
          render: (row) => formatCount(row.users),
        },
      ]}
    />
  );
}

function placeholderFailures(count: number): FailureRow[] {
  return Array.from({ length: count }, (_, i) => ({
    id: String(i),
    stage: "x",
    error: "x",
    count: 0,
    share: 0,
    exactShare: 0,
  }));
}

function placeholderEvents(count: number): EventRow[] {
  return Array.from({ length: count }, (_, i) => ({
    id: String(i),
    name: "x",
    count: 0,
    users: 0,
  }));
}

/** DashboardBody's own cards and panels with bones for the numbers and charts. */
function DashboardSkeleton({ compact }: { compact: boolean }) {
  const failures = useSkeletonRows(FAILURES_LAYOUT_KEY, 40, 3);
  const events = useSkeletonRows(EVENTS_LAYOUT_KEY, 40, 5);
  const chart = <ChartSkeleton height={heightWithLegend(chartHeight(compact))} />;
  return (
    <SkeletonStatus>
      <div className={compact ? "space-y-3" : "space-y-6"}>
        <div
          className={
            compact
              ? "grid auto-rows-fr grid-cols-3 gap-2"
              : "grid auto-rows-fr grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4"
          }
        >
          {KPI_LABELS.map((label) => (
            <KpiCard
              key={label}
              label={msg(label)}
              value={
                <Ghost>
                  <span className="rounded-sm">00</span>
                </Ghost>
              }
              detail={KPI_WITH_DETAIL.has(label) ? <Skeleton width={72} /> : undefined}
              accent="default"
              compact={compact}
            />
          ))}
        </div>
        <AnalyticsSection
          title={msg("dashboard.admin.section.growth")}
          className="border-border/60"
          compact={compact}
        >
          {chart}
        </AnalyticsSection>
        <AnalyticsSection
          title={msg("dashboard.admin.section.runs")}
          className="border-border/60"
          compact={compact}
        >
          <div className={compact ? "grid gap-4" : "grid gap-6 2xl:grid-cols-2"}>
            <div className="min-w-0">
              <PanelIntro
                title={msg("dashboard.admin.chart.runs")}
                help={msg("dashboard.admin.kpi.runs_help")}
                compact={compact}
              />
              {chart}
            </div>
            <div className="min-w-0">
              <PanelIntro
                title={msg("dashboard.admin.section.failures")}
                help={msg("dashboard.admin.failures_help")}
                compact={compact}
              />
              <Ghost>
                <FailuresTable rows={placeholderFailures(failures)} />
              </Ghost>
            </div>
          </div>
        </AnalyticsSection>
        <AnalyticsSection
          title={msg("dashboard.admin.section.usage")}
          className="border-border/60"
          compact={compact}
        >
          <div className="min-w-0">
            <PanelIntro
              title={msg("dashboard.admin.section.events")}
              help={msg("dashboard.admin.events_help")}
              compact={compact}
            />
            <Ghost>
              <EventsTable rows={placeholderEvents(events)} />
            </Ghost>
          </div>
        </AnalyticsSection>
      </div>
    </SkeletonStatus>
  );
}

/** The dashboard body for a loaded window. */
function DashboardBody({ data, compact }: { data: AdminDashboardResponse; compact: boolean }) {
  const { totals } = data;
  const rate = successRate(totals);
  const growth = useMemo(() => growthSeries(data.daily, formatDay), [data.daily]);
  const runs = useMemo(() => runSeries(data.daily, formatDay), [data.daily]);
  const failures = useMemo(() => failureRows(data.failure_reasons), [data.failure_reasons]);
  const events = useMemo(
    () => data.top_events.map((event) => ({ ...event, id: event.name })),
    [data.top_events],
  );
  // A new visit starts on the default range, so only that answer helps its skeleton.
  const opens = data.days === DEFAULT_RANGE;
  useRememberedCount(FAILURES_LAYOUT_KEY, opens ? failures.length : null);
  useRememberedCount(EVENTS_LAYOUT_KEY, opens ? events.length : null);

  const kpis: Array<{
    label: string;
    help: string;
    value: ReactNode;
    detail?: string;
    accent: "default" | "success" | "danger";
  }> = [
    {
      label: msg("dashboard.admin.kpi.signups"),
      help: msg("dashboard.admin.kpi.signups_help"),
      value: <AnimatedNumber value={totals.signups} />,
      accent: "default",
    },
    {
      label: msg("dashboard.admin.kpi.activated"),
      help: msg("dashboard.admin.kpi.activated_help"),
      value: <AnimatedNumber value={totals.activated} />,
      accent: "success",
    },
    {
      label: msg("dashboard.admin.kpi.active"),
      help: msg("dashboard.admin.kpi.active_help"),
      value: <AnimatedNumber value={totals.active_users} />,
      accent: "default",
    },
    {
      label: msg("dashboard.admin.kpi.runs"),
      help: msg("dashboard.admin.kpi.runs_help"),
      value: <AnimatedNumber value={totals.runs_started} />,
      detail:
        rate == null
          ? undefined
          : msg("dashboard.admin.kpi.runs_detail", {
              rate: Math.round(rate),
              failed: formatCount(totals.runs_failed),
            }),
      accent: totals.runs_failed > 0 ? "danger" : "default",
    },
    {
      label: msg("dashboard.admin.kpi.revenue"),
      help: msg("dashboard.admin.kpi.revenue_help"),
      value: <AnimatedNumber value={totals.revenue_cents} format={formatMoney} />,
      detail: msg("dashboard.admin.kpi.revenue_detail", {
        usage: formatMoney(totals.usage_cents),
      }),
      accent: "default",
    },
  ];
  // The compact view sits in the narrow settings panel, where side-by-side panels get cramped.
  const splitClass = compact ? "grid gap-4" : "grid gap-6 2xl:grid-cols-2";

  return (
    // The skeleton stands in the same place, so this fades in without a move.
    <div
      className={cn(
        "animate-in fade-in duration-200 motion-reduce:animate-none",
        compact ? "space-y-3" : "space-y-6",
      )}
    >
      <div
        className={
          compact
            ? "grid auto-rows-fr grid-cols-3 gap-2"
            : "grid auto-rows-fr grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4"
        }
      >
        {kpis.map((kpi) => (
          <KpiCard
            key={kpi.label}
            label={<Defined label={kpi.label} help={kpi.help} />}
            value={kpi.value}
            detail={kpi.detail}
            accent={kpi.accent}
            compact={compact}
          />
        ))}
      </div>

      <AnalyticsSection
        title={msg("dashboard.admin.section.growth")}
        className="border-border/60"
        compact={compact}
      >
        <DailyLines
          data={growth}
          series={growthLines()}
          yLabel={msg("dashboard.admin.chart.users")}
          height={chartHeight(compact)}
        />
      </AnalyticsSection>

      <AnalyticsSection
        title={msg("dashboard.admin.section.runs")}
        className="border-border/60"
        compact={compact}
      >
        <div className={splitClass}>
          <div className="min-w-0">
            <PanelIntro
              title={msg("dashboard.admin.chart.runs")}
              help={msg("dashboard.admin.kpi.runs_help")}
              compact={compact}
            />
            <StackedTimeline data={runs} granularity="day" height={chartHeight(compact)} />
          </div>
          <div className="min-w-0">
            <PanelIntro
              title={msg("dashboard.admin.section.failures")}
              help={msg("dashboard.admin.failures_help")}
              compact={compact}
            />
            <FailuresTable rows={failures} />
          </div>
        </div>
      </AnalyticsSection>

      <AnalyticsSection
        title={msg("dashboard.admin.section.usage")}
        className="border-border/60"
        compact={compact}
      >
        <div className="min-w-0">
          <PanelIntro
            title={msg("dashboard.admin.section.events")}
            help={msg("dashboard.admin.events_help")}
            compact={compact}
          />
          <EventsTable rows={events} />
        </div>
      </AnalyticsSection>
    </div>
  );
}

/**
 * Admin-only dashboard: signups, activation, active users, runs and why they
 * fail, money and product events. A 403 from
 * the backend hides it, so a stale admin flag never shows a broken panel.
 * `compact` draws the same sections smaller, with definitions on hover only.
 */
export function AdminDashboard({
  active,
  compact = false,
}: {
  active: boolean;
  compact?: boolean;
}) {
  const [days, setDays] = useState<AdminRange>(DEFAULT_RANGE);
  const [dashboard, setDashboard] = useState<LoadState<AdminDashboardResponse>>({
    kind: "loading",
  });

  const [refreshing, setRefreshing] = useState(false);
  const latest = useRef(0);

  // A new range keeps the last one dimmed on screen, so its numbers roll to the new values.
  const loadDashboard = useCallback(async (window: AdminRange) => {
    const request = ++latest.current;
    setDashboard((prev) => (prev.kind === "ready" ? prev : { kind: "loading" }));
    setRefreshing(true);
    const next = await getAdminDashboard(window).then(
      (data): LoadState<AdminDashboardResponse> => ({ kind: "ready", data }),
      (err: unknown) => stateFromError<AdminDashboardResponse>(err),
    );
    // A slow answer for an earlier range must not replace the range on show.
    if (request !== latest.current) return;
    setDashboard(next);
    setRefreshing(false);
  }, []);

  useEffect(() => {
    if (active) void loadDashboard(days);
  }, [active, days, loadDashboard]);

  const wait = useWait({
    key: `admin-dashboard:${days}`,
    active: refreshing,
    failed: dashboard.kind !== "ready",
  });

  if (dashboard.kind === "forbidden") return null;

  return (
    <div className={compact ? "space-y-3" : "space-y-6"}>
      <div className="flex flex-wrap items-center justify-end gap-2">
        <Segmented
          size="sm"
          label={msg("dashboard.admin.range_label")}
          value={String(days)}
          onChange={(next) => setDays(Number(next) as AdminRange)}
          options={ADMIN_RANGES.map((range) => ({
            value: String(range),
            label: msg("dashboard.admin.range_days", { days: range }),
          }))}
        />
      </div>

      <div className="relative">
        <WaitProgress wait={wait} label={msg("dashboard.admin.loading")} floating />
        {dashboard.kind === "loading" && <DashboardSkeleton compact={compact} />}
        {dashboard.kind === "error" && (
          <InlineErrorRow
            message={msg("dashboard.admin.load_failed")}
            action={
              <RetryIconButton
                label={msg("dashboard.admin.retry")}
                onClick={() => void loadDashboard(days)}
              />
            }
          />
        )}
        {dashboard.kind === "ready" && (
          <div
            className={cn(
              "transition-opacity duration-200 motion-reduce:transition-none",
              refreshing && "opacity-50",
            )}
            aria-busy={refreshing}
          >
            <DashboardBody data={dashboard.data} compact={compact} />
          </div>
        )}
      </div>
    </div>
  );
}
