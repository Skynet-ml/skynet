import { memo, useEffect } from "react";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import dynamic from "next/dynamic";
import { AnimatedNumber } from "@/shared/ui/motion";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { HelpTip } from "@/shared/ui/help-tip";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { formatElapsed } from "@/shared/lib";
import type { DashboardAnalytics } from "@/shared/lib/api";
import { rememberLayout } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { tip } from "@/shared/lib/tooltips";
import { STATUS_COLORS } from "../constants";
import { ANALYTICS_LAYOUT_KEY, analyticsShape } from "../lib/analytics-shape";
import { AnalyticsEmpty } from "./AnalyticsEmpty";
import { AnalyticsFilterChips } from "./AnalyticsFilterChips";
import {
  heightWithLegend,
  KPI_PANEL_CLASS,
  KpiCard,
  kpiLabels,
  ModelBars,
  pointsAccent,
  pointsValue,
  RangeControl,
  ShareBars,
} from "./AnalyticsParts";
import { AnalyticsSection } from "./AnalyticsSection";
import { AnalyticsTabSkeleton } from "./AnalyticsTabSkeleton";
import { Leaderboard, OptimizerTable } from "./AnalyticsTables";
import { ChartSkeleton } from "@/shared/ui/rows-skeleton";
import type { ChartData, HistogramBar } from "../lib/transform-chart-data";
import type { AnalyticsBucket, UseAnalyticsFiltersReturn } from "../hooks/use-analytics-filters";

const RangeHistogram = dynamic(() => import("./AnalyticsCharts").then((m) => m.RangeHistogram), {
  ssr: false,
  loading: () => <ChartSkeleton height={240} />,
});
const StackedTimeline = dynamic(() => import("./AnalyticsCharts").then((m) => m.StackedTimeline), {
  ssr: false,
  loading: () => <ChartSkeleton height={heightWithLegend(220)} />,
});
const SharingBreakdown = dynamic(() => import("./UsageCharts"), {
  ssr: false,
  loading: () => <ChartSkeleton height={260} />,
});

function preloadCharts() {
  void import("./AnalyticsCharts");
  void import("./UsageCharts");
}

type AnalyticsTabProps = {
  analyticsLoading: boolean;
  /** The data on hand answers the filters before these. */
  analyticsStale: boolean;
  analyticsError: boolean;
  analyticsData: DashboardAnalytics | null;
  chartData: ChartData;
  filters: UseAnalyticsFiltersReturn;
  sessionUser: string;
  onOpenJob: (optimizationId: string) => void;
};

function AnalyticsTabImpl({
  analyticsLoading,
  analyticsStale,
  analyticsError,
  analyticsData,
  chartData,
  filters,
  sessionUser,
  onOpenJob,
}: AnalyticsTabProps) {
  const {
    range,
    date,
    dateTo,
    owner,
    access,
    setRange,
    setOptimizer,
    setModel,
    setStatus,
    setDateRange,
    setCustomRange,
    setOwner,
    setAccess,
    setImprovement,
    setRuntime,
    hasFilters,
  } = filters;

  const bucketFilter = (setter: (bucket: AnalyticsBucket | null) => void) => (bar: HistogramBar) =>
    setter({ lower: bar.lower, upper: bar.upper, label: bar.label });

  const showOwners = chartData.ownerUsage.length > 1 || Boolean(owner);
  const showAccess = chartData.accessUsage.length > 1 || Boolean(access);

  // An empty state of the filters before says nothing about these, so it gives way to bones.
  const loading =
    analyticsLoading &&
    (analyticsData === null || (analyticsStale && analyticsData.filtered_total === 0));
  const wait = useWait({
    key: "dashboard-analytics",
    active: loading || (analyticsLoading && analyticsStale),
    failed: analyticsError,
  });
  const waitProgress = (
    <WaitProgress wait={wait} label={msg("dashboard.analytics.loading")} floating />
  );
  // Start the chart code with the data request, not after it lands.
  useEffect(preloadCharts, []);
  // Filters do not outlive the visit, so only the unfiltered shape helps the next one.
  const shape =
    loading || analyticsStale || hasFilters
      ? null
      : JSON.stringify(
          analyticsShape(chartData, {
            filteredTotal: analyticsData?.filtered_total ?? 0,
            sharing: showOwners || showAccess,
          }),
        );
  useEffect(() => {
    if (shape) rememberLayout(ANALYTICS_LAYOUT_KEY, JSON.parse(shape));
  }, [shape]);

  const toolbar = (
    <div className="flex flex-col gap-3">
      <RangeControl
        value={range}
        from={date}
        to={dateTo}
        onPreset={setRange}
        onCustom={setCustomRange}
      />
      <AnalyticsFilterChips filters={filters} sessionUser={sessionUser} />
    </div>
  );

  if (loading) {
    return (
      <div className="relative" aria-busy="true">
        <AnalyticsTabSkeleton toolbar={hasFilters ? toolbar : undefined} />
        {waitProgress}
      </div>
    );
  }

  if ((analyticsData?.filtered_total ?? 0) === 0) {
    if (hasFilters) {
      return (
        <div className="space-y-6">
          {toolbar}
          <AnalyticsEmpty variant="no-results" />
        </div>
      );
    }
    return <AnalyticsEmpty variant="no-data" />;
  }

  const kpis = chartData.kpis;
  const labels = kpiLabels();
  const noSuccessMessage = msg("dashboard.analytics.no_successful_runs");

  return (
    <div className={cn("space-y-6", KPI_PANEL_CLASS)}>
      {toolbar}

      <div className="relative" aria-busy={analyticsStale}>
        {analyticsStale && waitProgress}
        <div
          className={cn(
            "space-y-6 transition-opacity duration-200",
            analyticsStale && "opacity-50",
          )}
        >
          {chartData.truncated && (
            <InlineWarningRow message={msg("dashboard.analytics.truncated")} />
          )}

          {/* The cards stay mounted on a filter change, so their numbers roll. */}
          {kpis && (
            <div className="grid auto-rows-fr grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4 xl:grid-cols-5">
              <KpiCard
                label={labels[0]}
                accent="default"
                value={<AnimatedNumber value={kpis.total} />}
                detail={
                  kpis.runningCount > 0
                    ? formatMsg("dashboard.analytics.kpi_running_detail", {
                        p1: kpis.runningCount,
                      })
                    : undefined
                }
              />
              <KpiCard
                label={labels[1]}
                accent="default"
                value={
                  <AnimatedNumber
                    value={Math.round(kpis.successRate)}
                    format={(value) => `${Math.round(value)}%`}
                  />
                }
              />
              <KpiCard
                label={labels[2]}
                accent={pointsAccent(kpis.avgImprovement)}
                value={pointsValue(kpis.avgImprovement)}
              />
              <KpiCard
                label={labels[3]}
                accent="default"
                valueDir="ltr"
                value={
                  kpis.avgRuntimeSeconds == null ? (
                    "—"
                  ) : (
                    <AnimatedNumber value={kpis.avgRuntimeSeconds} format={formatElapsed} />
                  )
                }
              />
              <KpiCard
                label={labels[4]}
                accent={kpis.bestImprovement == null ? "default" : "warning"}
                value={pointsValue(kpis.bestImprovement)}
              />
            </div>
          )}

          {/* No entry motion: the skeleton already draws this layout, and new filters
          update the charts in place. */}
          <div>
            <AnalyticsSection
              title={msg("dashboard.analytics.section_distributions")}
              className="@container border-border/60"
            >
              <div className="grid gap-6 @min-[48rem]:grid-cols-2">
                <div className="min-w-0">
                  <PanelHeading>{msg("dashboard.analytics.improvement_histogram")}</PanelHeading>
                  <RangeHistogram
                    data={chartData.improvementHistogram}
                    unitLabel={msg("dashboard.analytics.axis_points")}
                    emptyMessage={noSuccessMessage}
                    onBucketClick={bucketFilter(setImprovement)}
                  />
                </div>
                <div className="min-w-0">
                  <PanelHeading>
                    {msg("auto.features.dashboard.components.analyticstab.26")}
                  </PanelHeading>
                  <RangeHistogram
                    data={chartData.runtimeHistogram}
                    unitLabel={msg("dashboard.analytics.axis_minutes")}
                    onBucketClick={bucketFilter(setRuntime)}
                  />
                </div>
              </div>
            </AnalyticsSection>
          </div>

          <div>
            <AnalyticsSection
              title={
                <HelpTip text={tip("analytics.submissions_per_day")}>
                  {msg("auto.features.dashboard.components.analyticstab.30")}
                </HelpTip>
              }
              className="border-border/60"
            >
              <StackedTimeline
                data={chartData.timeline}
                granularity={chartData.timelineGranularity}
                onSelect={setDateRange}
              />
            </AnalyticsSection>
          </div>

          {chartData.optimizerStats.length > 0 && (
            <div>
              <AnalyticsSection
                title={
                  <HelpTip text={tip("analytics.optimizer_comparison")}>
                    {msg("dashboard.analytics.optimizer_comparison")}
                  </HelpTip>
                }
                className="border-border/60"
              >
                <OptimizerTable rows={chartData.optimizerStats} onSelect={setOptimizer} />
              </AnalyticsSection>
            </div>
          )}

          <div>
            <AnalyticsSection
              title={msg("dashboard.analytics.section_breakdown")}
              className="border-border/60"
            >
              <div className="min-w-0">
                <PanelHeading>
                  {msg("auto.features.dashboard.components.analyticstab.22")}
                </PanelHeading>
                <ShareBars
                  bars={chartData.status}
                  color={(bar) => STATUS_COLORS[bar.key] ?? "var(--color-chart-5)"}
                  onSelect={setStatus}
                />
              </div>
            </AnalyticsSection>
          </div>

          {chartData.modelStats.length > 0 && (
            <div>
              <AnalyticsSection
                title={msg("auto.features.dashboard.components.analyticstab.33")}
                className="border-border/60"
              >
                <ModelBars models={chartData.modelStats} onSelect={setModel} />
              </AnalyticsSection>
            </div>
          )}

          {chartData.topJobs.length > 0 && (
            <div>
              <AnalyticsSection
                title={
                  <HelpTip text={tip("analytics.leaderboard")}>
                    {msg("dashboard.analytics.leaderboard")}
                  </HelpTip>
                }
                className="border-border/60"
              >
                <Leaderboard jobs={chartData.topJobs} onOpenJob={onOpenJob} />
              </AnalyticsSection>
            </div>
          )}

          {(showOwners || showAccess) && (
            <div>
              <AnalyticsSection
                title={msg("dashboard.analytics.sharing_breakdown")}
                className="border-border/60"
              >
                <SharingBreakdown
                  owners={chartData.ownerUsage}
                  access={chartData.accessUsage}
                  showOwners={showOwners}
                  showAccess={showAccess}
                  sessionUser={sessionUser}
                  onOwnerSelect={setOwner}
                  onAccessSelect={setAccess}
                />
              </AnalyticsSection>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export const AnalyticsTab = memo(AnalyticsTabImpl);
