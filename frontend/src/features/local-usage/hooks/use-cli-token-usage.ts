"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { clampSpan } from "@/shared/ui/range-picker";
import { parseTokenReport, type TokenReport } from "../lib/token-usage";

/** The periods the page offers, in days; the backend accepts only these. */
export const USAGE_PERIODS = [1, 7, 30, 90] as const;
export type UsagePeriod = (typeof USAGE_PERIODS)[number];
/** The longest from/to range in days, both days included: the backend's MAX_SPAN_DAYS. */
export const MAX_SPAN_DAYS = 366;

const PERIOD_KEY = "skynet.localUsagePeriod";
const DEFAULT_PERIOD: UsagePeriod = 7;

/** The period the user last picked, or 7 days. */
function readPeriod(): UsagePeriod {
  try {
    const stored = Number(window.localStorage.getItem(PERIOD_KEY));
    return USAGE_PERIODS.find((days) => days === stored) ?? DEFAULT_PERIOD;
  } catch {
    return DEFAULT_PERIOD;
  }
}

/** The user's time zone, so a day on the chart is the user's own day. */
function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/**
 * The token and cost report of the local CLIs for the picked period or from/to range.
 *
 * A cold read scans every log of the period and can take many seconds, so
 * the hook reads only on mount and on a period or range change, and keeps
 * the last report on screen while the next one loads. A range reads once both
 * of its days are set. A failed read keeps the report only when it covers the
 * picked period or range. Hosted builds never call the route.
 */
export function useCliTokenUsage(): {
  report: TokenReport | null;
  loading: boolean;
  failed: boolean;
  days: UsagePeriod | "custom";
  customFrom: string | null;
  customTo: string | null;
  setDays: (days: UsagePeriod) => void;
  setCustom: (from: string | null, to: string | null) => void;
} {
  const enabled = isLocalMode();
  const [days, setDaysState] = React.useState<UsagePeriod | "custom">(DEFAULT_PERIOD);
  const [customFrom, setCustomFrom] = React.useState<string | null>(null);
  const [customTo, setCustomTo] = React.useState<string | null>(null);
  const [report, setReport] = React.useState<TokenReport | null>(null);
  const [loading, setLoading] = React.useState(enabled);
  const [failed, setFailed] = React.useState(false);
  const [ready, setReady] = React.useState(false);
  // The query of the report on screen: a custom 7-day range and the 7-day period have the same `days`.
  const heldQuery = React.useRef<string | null>(null);

  // The stored period is read after hydration, so the server render still matches.
  React.useLayoutEffect(() => {
    setDaysState(readPeriod());
    setReady(true);
  }, []);

  React.useEffect(() => {
    if (!enabled || !ready) return;
    const query =
      days !== "custom"
        ? new URLSearchParams({ days: String(days), tz: timeZone() })
        : customFrom && customTo
          ? new URLSearchParams({ since: customFrom, until: customTo, tz: timeZone() })
          : null;
    // A half-set range reads nothing; the cleanup of a read in flight left `loading` on.
    if (!query) {
      setLoading(false);
      return;
    }
    let current = true;
    setLoading(true);
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/tokens?${query}`, {
      method: "GET",
    })
      .then(async (res) => {
        if (!res.ok) throw new Error(`local token usage ${res.status}`);
        const next = parseTokenReport(await res.json());
        if (!next) throw new Error("local token usage shape");
        if (!current) return;
        heldQuery.current = query.toString();
        setReport(next);
        setFailed(false);
      })
      .catch(() => {
        if (!current) return;
        setFailed(true);
        // A report of another period or range must not stand under the picked one.
        if (heldQuery.current !== query.toString()) {
          heldQuery.current = null;
          setReport(null);
        }
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [enabled, ready, days, customFrom, customTo]);

  const setDays = React.useCallback((next: UsagePeriod) => {
    setDaysState(next);
    try {
      window.localStorage.setItem(PERIOD_KEY, String(next));
    } catch {
      // A blocked storage only forgets the period at the next start.
    }
  }, []);

  const setCustom = React.useCallback((from: string | null, to: string | null) => {
    // A longer range gets a 422 from the backend, so it loses days at its start.
    const [first, last] = clampSpan(from, to, MAX_SPAN_DAYS);
    setDaysState("custom");
    setCustomFrom(first);
    setCustomTo(last);
  }, []);

  return { report, loading, failed, days, customFrom, customTo, setDays, setCustom };
}
