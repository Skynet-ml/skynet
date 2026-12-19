"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { parseTokenReport, type TokenReport } from "../lib/token-usage";

/** The periods the page offers, in days; the backend accepts only these. */
export const USAGE_PERIODS = [1, 7, 30, 90] as const;
export type UsagePeriod = (typeof USAGE_PERIODS)[number];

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
 * The token and cost report of the local CLIs for the picked period.
 *
 * A cold read scans every log of the period and can take many seconds, so
 * the hook reads only on mount, on a period change and on refresh, and keeps
 * the last report on screen while the next one loads. A failed read keeps the
 * report only when it covers the picked period. Hosted builds never call the
 * route.
 */
export function useCliTokenUsage(): {
  report: TokenReport | null;
  loading: boolean;
  failed: boolean;
  days: UsagePeriod;
  setDays: (days: UsagePeriod) => void;
  refresh: () => void;
} {
  const enabled = isLocalMode();
  const [days, setDaysState] = React.useState<UsagePeriod>(DEFAULT_PERIOD);
  const [report, setReport] = React.useState<TokenReport | null>(null);
  const [loading, setLoading] = React.useState(enabled);
  const [failed, setFailed] = React.useState(false);
  const [reads, setReads] = React.useState(0);
  const [ready, setReady] = React.useState(false);

  // The stored period is read after hydration, so the server render still matches.
  React.useLayoutEffect(() => {
    setDaysState(readPeriod());
    setReady(true);
  }, []);

  React.useEffect(() => {
    if (!enabled || !ready) return;
    let current = true;
    setLoading(true);
    const query = new URLSearchParams({ days: String(days), tz: timeZone() });
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/tokens?${query}`, {
      method: "GET",
    })
      .then(async (res) => {
        if (!res.ok) throw new Error(`local token usage ${res.status}`);
        const next = parseTokenReport(await res.json());
        if (!next) throw new Error("local token usage shape");
        if (!current) return;
        setReport(next);
        setFailed(false);
      })
      .catch(() => {
        if (!current) return;
        setFailed(true);
        // A report of another period must not stand under the picked one.
        setReport((held) => (held?.days === days ? held : null));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [enabled, ready, days, reads]);

  const setDays = React.useCallback((next: UsagePeriod) => {
    setDaysState(next);
    try {
      window.localStorage.setItem(PERIOD_KEY, String(next));
    } catch {
      // A blocked storage only forgets the period at the next start.
    }
  }, []);
  const refresh = React.useCallback(() => setReads((count) => count + 1), []);

  return { report, loading, failed, days, setDays, refresh };
}
