import { useCallback, useEffect, useRef, useState } from "react";
import { getDashboardAnalytics, type DashboardAnalytics } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { useSourceSwap } from "@/shared/hooks/use-source-swap";
import type { AnalyticsBucket, AnalyticsRange } from "./use-analytics-filters";

type UseDashboardAnalyticsArgs = {
  source?: ApiSource;
  sessionUser: string;
  isAdmin: boolean;
  activeTab: string;
  range: AnalyticsRange;
  optimizer: string;
  model: string;
  status: string;
  date: string | null;
  dateTo: string | null;
  owner: string | null;
  access: string | null;
  improvement: AnalyticsBucket | null;
  runtime: AnalyticsBucket | null;
};

export type UseDashboardAnalyticsReturn = {
  analyticsData: DashboardAnalytics | null;
  analyticsLoading: boolean;
  /** The data on hand is the answer of the filters before; the new answer is not in yet. */
  analyticsStale: boolean;
  analyticsError: boolean;
  /** The filters of the newest request. */
  analyticsQuery: string;
  fetchDashboardAnalytics: () => Promise<void>;
};

const RANGE_DAYS: Record<AnalyticsRange, number | undefined> = {
  "7d": 7,
  "30d": 30,
  "90d": 90,
  all: undefined,
};

export function useDashboardAnalytics({
  source,
  sessionUser,
  isAdmin,
  activeTab,
  range,
  optimizer,
  model,
  status,
  date,
  dateTo,
  owner,
  access,
  improvement,
  runtime,
}: UseDashboardAnalyticsArgs): UseDashboardAnalyticsReturn {
  // The last answer, with the query and the account it belongs to.
  const [answer, setAnswer] = useState<{
    data: DashboardAnalytics;
    queryKey: string;
    scopeKey: string;
  } | null>(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(false);
  const [analyticsError, setAnalyticsError] = useState(false);
  const requestId = useRef(0);
  const queryKey = JSON.stringify([
    source, isAdmin, sessionUser, range, optimizer, model, status, date, dateTo, owner, access,
    improvement?.lower, improvement?.upper, runtime?.lower, runtime?.upper,
  ]);
  const scopeKey = JSON.stringify([source, isAdmin, sessionUser]);
  const currentQuery = useRef(queryKey);
  const swapping = useSourceSwap(source);

  const fetchDashboardAnalytics = useCallback(async () => {
    const username = isAdmin ? undefined : sessionUser || undefined;
    // Match the jobs list: hosted Mac tokens are non-admin even when the
    // frontend calls this account an admin. Backend admins ignore this flag.
    const includeShared = true;
    const id = ++requestId.current;
    setAnalyticsLoading(true);
    if (currentQuery.current !== queryKey) {
      currentQuery.current = queryKey;
      setAnalyticsError(false);
    }
    try {
      const result = await getDashboardAnalytics({
        source,
        username,
        days: RANGE_DAYS[range],
        optimizer: optimizer !== "all" ? optimizer : undefined,
        model: model !== "all" ? model : undefined,
        status: status !== "all" ? status : undefined,
        date: date ?? undefined,
        date_to: dateTo ?? undefined,
        include_shared: includeShared,
        owner: owner ?? undefined,
        access: access ?? undefined,
        improvement_min: improvement?.lower,
        improvement_max: improvement?.upper,
        runtime_min: runtime?.lower,
        runtime_max: runtime?.upper,
      });
      if (id === requestId.current) {
        setAnswer({ data: result, queryKey, scopeKey });
        setAnalyticsError(false);
      }
    } catch {
      if (id === requestId.current) {
        setAnalyticsError(true);
        // Counts of other filters are no answer to these, so the error row stands alone.
        setAnswer((last) => (last?.queryKey === queryKey ? last : null));
      }
    } finally {
      if (id === requestId.current) setAnalyticsLoading(false);
    }
  }, [
    queryKey,
    scopeKey,
    source,
    isAdmin,
    sessionUser,
    range,
    optimizer,
    model,
    status,
    date,
    dateTo,
    owner,
    access,
    improvement,
    runtime,
  ]);

  useEffect(() => {
    if (activeTab !== "analytics") return;
    void fetchDashboardAnalytics();
  }, [activeTab, fetchDashboardAnalytics]);

  useEffect(() => onLinkChange(() => {
    if (activeTab === "analytics") void fetchDashboardAnalytics();
  }), [activeTab, fetchDashboardAnalytics]);

  // The charts stay during a refresh, and dimmed while a new filter loads. A new
  // source or user never shows the counts of the one before. The skeleton stays up
  // for the whole swap, even when the new side answers at once.
  const shown = !swapping && answer?.scopeKey === scopeKey ? answer : null;
  return {
    analyticsData: shown?.data ?? null,
    // The first frame has no request yet, but it is a wait and not an empty answer.
    analyticsLoading:
      analyticsLoading ||
      swapping ||
      (activeTab === "analytics" && shown === null && !analyticsError),
    analyticsStale: shown !== null && shown.queryKey !== queryKey,
    analyticsError,
    analyticsQuery: queryKey,
    fetchDashboardAnalytics,
  };
}
