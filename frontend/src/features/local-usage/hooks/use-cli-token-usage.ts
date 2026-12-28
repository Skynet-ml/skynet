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

/** The period of a token report. */
interface TokenPeriod {
  days: UsagePeriod | "custom";
  customFrom: string | null;
  customTo: string | null;
}

/** The query of a period; null while a custom range has only one end. */
function periodQuery({ days, customFrom, customTo }: TokenPeriod): URLSearchParams | null {
  if (days !== "custom") return new URLSearchParams({ days: String(days), tz: timeZone() });
  if (!customFrom || !customTo) return null;
  return new URLSearchParams({ since: customFrom, until: customTo, tz: timeZone() });
}

async function fetchTokenReport(query: string): Promise<TokenReport> {
  const res = await fetchWithAuthRetry(
    `${getRuntimeEnv().apiUrl}/local/cli-usage/tokens?${query}`,
    { method: "GET" },
  );
  if (!res.ok) throw new Error(`local token usage ${res.status}`);
  const next = parseTokenReport(await res.json());
  if (!next) throw new Error("local token usage shape");
  return next;
}

/** The cost and tokens of one account of a CLI. Reads nothing without an account. */
export function useAccountTokenUsage(
  account: { cli: string; id: string } | null,
  period: TokenPeriod | undefined,
): { report: TokenReport | null; loading: boolean; failed: boolean } {
  const owner = account ? `${account.cli}/${account.id}` : null;
  const [held, setHeld] = React.useState<{
    owner: string;
    query: string;
    report: TokenReport | null;
  } | null>(null);
  const params = account && period && isLocalMode() ? periodQuery(period) : null;
  if (params && account) {
    params.set("cli", account.cli);
    params.set("account", account.id);
  }
  const query = params?.toString() ?? null;

  React.useEffect(() => {
    if (!query || !owner) return;
    let current = true;
    void fetchTokenReport(query)
      .catch(() => null)
      .then((report) => {
        if (current) setHeld({ owner, query, report });
      });
    return () => {
      current = false;
    };
  }, [owner, query]);

  // The numbers of one account must never stand under the name of another one.
  const shown = held?.owner === owner ? held : null;
  const loading = query !== null && shown?.query !== query;
  return {
    report: shown?.report ?? null,
    loading,
    failed: !loading && shown !== null && shown.report === null,
  };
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
    const query = periodQuery({ days, customFrom, customTo })?.toString();
    // A half-set range reads nothing; the cleanup of a read in flight left `loading` on.
    if (!query) {
      setLoading(false);
      return;
    }
    let current = true;
    setLoading(true);
    fetchTokenReport(query)
      .then((next) => {
        if (!current) return;
        heldQuery.current = query;
        setReport(next);
        setFailed(false);
      })
      .catch(() => {
        if (!current) return;
        setFailed(true);
        // A report of another period or range must not stand under the picked one.
        if (heldQuery.current !== query) {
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
