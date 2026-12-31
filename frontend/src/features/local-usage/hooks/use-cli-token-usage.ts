"use client";

import * as React from "react";
import { useWait, type MeasuredProgress, type Wait } from "@/shared/hooks/use-wait";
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
const PROGRESS_POLL_MS = 500;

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

async function fetchTokenReport(query: string, read: string): Promise<TokenReport> {
  const res = await fetchWithAuthRetry(
    `${getRuntimeEnv().apiUrl}/local/cli-usage/tokens?${query}&read=${read}`,
    { method: "GET" },
  );
  if (!res.ok) throw new Error(`local token usage ${res.status}`);
  const next = parseTokenReport(await res.json());
  if (!next) throw new Error("local token usage shape");
  return next;
}

/** How far the read with this id is; null when the backend does not know it (yet, or any more). */
async function fetchTokenProgress(read: string): Promise<MeasuredProgress | null> {
  const res = await fetchWithAuthRetry(
    `${getRuntimeEnv().apiUrl}/local/cli-usage/tokens/progress?read=${read}`,
    { method: "GET" },
  );
  if (!res.ok) return null;
  const body = (await res.json()) as { done: number; total: number; elapsed_ms: number } | null;
  return body && { done: body.done, total: body.total, elapsedMs: body.elapsed_ms };
}

/** Read a token report and follow its progress until it ends or `stop` runs. */
function startTokenRead(
  query: string,
  onProgress: (progress: MeasuredProgress) => void,
): { report: Promise<TokenReport>; stop: () => void } {
  const read = crypto.randomUUID();
  let running = true;
  const poll = async () => {
    // A lost answer only leaves the last progress on screen until the next one.
    const progress = await fetchTokenProgress(read).catch(() => null);
    if (!running) return;
    if (progress) onProgress(progress);
    timer = setTimeout(poll, PROGRESS_POLL_MS);
  };
  let timer = setTimeout(poll, PROGRESS_POLL_MS);
  const stop = () => {
    running = false;
    clearTimeout(timer);
  };
  return { report: fetchTokenReport(query, read).finally(stop), stop };
}

/** The cost and tokens of one account of a CLI. Reads nothing without an account. */
export function useAccountTokenUsage(
  account: { cli: string; id: string } | null,
  period: TokenPeriod | undefined,
): { report: TokenReport | null; loading: boolean; failed: boolean; wait: Wait | null } {
  const owner = account ? `${account.cli}/${account.id}` : null;
  const [held, setHeld] = React.useState<{
    owner: string;
    query: string;
    report: TokenReport | null;
  } | null>(null);
  const [measured, setMeasured] = React.useState<MeasuredProgress | null>(null);
  const params = account && period && isLocalMode() ? periodQuery(period) : null;
  if (params && account) {
    params.set("cli", account.cli);
    params.set("account", account.id);
  }
  const query = params?.toString() ?? null;

  React.useEffect(() => {
    if (!query || !owner) return;
    let current = true;
    setMeasured(null);
    const read = startTokenRead(query, setMeasured);
    void read.report
      .catch(() => null)
      .then((report) => {
        if (current) setHeld({ owner, query, report });
      });
    return () => {
      current = false;
      read.stop();
    };
  }, [owner, query]);

  // The numbers of one account must never stand under the name of another one.
  const shown = held?.owner === owner ? held : null;
  const loading = query !== null && shown?.query !== query;
  const failed = !loading && shown !== null && shown.report === null;
  const wait = useWait({
    key: `usage:tokens:${account?.cli}:${period?.days}`,
    // The account and the dates; the key is stored, so they stay out of it.
    subject: query,
    active: loading,
    // Without a query the read did not end: its time teaches nothing.
    failed: failed || query === null,
    measured,
  });
  return { report: shown?.report ?? null, loading, failed, wait };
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
  /** The progress of a read that takes long. */
  wait: Wait | null;
  days: UsagePeriod | "custom";
  /** The period of the report on screen, which can be older than `days`. */
  reportDays: UsagePeriod | "custom" | null;
  customFrom: string | null;
  customTo: string | null;
  setDays: (days: UsagePeriod) => void;
  setCustom: (from: string | null, to: string | null) => void;
  /** Read the same period again, for example after a price changed. */
  reload: () => void;
} {
  const enabled = isLocalMode();
  const [round, setRound] = React.useState(0);
  const [days, setDaysState] = React.useState<UsagePeriod | "custom">(DEFAULT_PERIOD);
  const [customFrom, setCustomFrom] = React.useState<string | null>(null);
  const [customTo, setCustomTo] = React.useState<string | null>(null);
  const [held, setHeld] = React.useState<{
    report: TokenReport;
    days: UsagePeriod | "custom";
  } | null>(null);
  const [loading, setLoading] = React.useState(enabled);
  const [failed, setFailed] = React.useState(false);
  const [measured, setMeasured] = React.useState<MeasuredProgress | null>(null);
  const [ready, setReady] = React.useState(false);
  // The query of the report on screen: a custom 7-day range and the 7-day period have the same `days`.
  const heldQuery = React.useRef<string | null>(null);

  const query = periodQuery({ days, customFrom, customTo })?.toString() ?? null;

  // The stored period is read after hydration, so the server render still matches.
  React.useLayoutEffect(() => {
    setDaysState(readPeriod());
    setReady(true);
  }, []);

  React.useEffect(() => {
    if (!enabled || !ready) return;
    // A half-set range reads nothing; the cleanup of a read in flight left `loading` on.
    if (!query) {
      setLoading(false);
      return;
    }
    let current = true;
    setLoading(true);
    setMeasured(null);
    const read = startTokenRead(query, setMeasured);
    read.report
      .then((next) => {
        if (!current) return;
        heldQuery.current = query;
        setHeld({ report: next, days });
        setFailed(false);
      })
      .catch(() => {
        if (!current) return;
        setFailed(true);
        // A report of another period or range must not stand under the picked one.
        if (heldQuery.current !== query) {
          heldQuery.current = null;
          setHeld(null);
        }
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
      read.stop();
    };
  }, [enabled, ready, query, days, round]);

  const wait = useWait({
    key: `usage:tokens:${days}`,
    subject: query,
    active: loading,
    // A half-set range stops the read before its end, so its time teaches nothing.
    failed: failed || query === null,
    measured,
  });

  const setDays = React.useCallback((next: UsagePeriod) => {
    setDaysState(next);
    try {
      window.localStorage.setItem(PERIOD_KEY, String(next));
    } catch {
      // A blocked storage only forgets the period at the next start.
    }
  }, []);

  const reload = React.useCallback(() => setRound((n) => n + 1), []);

  const setCustom = React.useCallback((from: string | null, to: string | null) => {
    // A longer range gets a 422 from the backend, so it loses days at its start.
    const [first, last] = clampSpan(from, to, MAX_SPAN_DAYS);
    setDaysState("custom");
    setCustomFrom(first);
    setCustomTo(last);
  }, []);

  return {
    report: held?.report ?? null,
    loading,
    failed,
    wait,
    days,
    reportDays: held?.days ?? null,
    customFrom,
    customTo,
    setDays,
    setCustom,
    reload,
  };
}
