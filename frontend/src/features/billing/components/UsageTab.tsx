"use client";

import * as React from "react";
import { APP_NAME } from "@/shared/lib/brand";
import { msg } from "@/shared/lib/messages";
import { useLocale } from "@/shared/providers";
import { getUsage, hostedRunsAvailable, type BillingUsageResponse } from "@/shared/lib/api";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useSourceSwap } from "@/shared/hooks/use-source-swap";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { clampSpan, RangePicker } from "@/shared/ui/range-picker";
import {
  MAX_SPAN_DAYS,
  TokenUsageBlocks,
  TokenUsageSkeleton,
  USAGE_PERIODS,
  type UsagePeriod,
} from "@/features/local-usage";
import { useBalance } from "../providers/balance-provider";
import { type UsageEntry } from "../lib/wallet";
import { usageReport, type UsagePeriodWindow } from "../lib/usage-report";

const ENTRY_CAP = 200;
const DAY_MS = 86_400_000;
const MODELS_KEY = "usage:models:hosted";
const DEFAULT_PERIOD: UsagePeriod = 7;
// The share bar and series take the ink color: the web account has no CLI color.
const SKYNET_COLOR = "var(--foreground)";

/** The user's time zone, so a day on the chart is the user's own day, as on the local tab. */
function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** The local calendar day of an instant, as YYYY-MM-DD. */
function localDay(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/**
 * Resolve the picked period to the query bounds, with the local tab's rule: the past 24 hours
 * for one day, else whole local days up to now (today included).
 */
function periodBounds(
  period: UsagePeriod | "custom",
  customFrom: string | null,
  customTo: string | null,
): { startIso: string; endIso: string; window: UsagePeriodWindow } {
  const now = new Date();
  const zone = timeZone();
  let start: Date;
  let end = now;
  if (period === "custom") {
    const to = customTo ?? localDay(now);
    const from = customFrom ?? to;
    start = new Date(`${from}T00:00:00.000`);
    const last = new Date(`${to}T23:59:59.999`);
    if (last < now) end = last;
  } else if (period === 1) {
    start = new Date(now.getTime() - DAY_MS);
  } else {
    start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (period - 1));
  }
  const sinceDay = localDay(start);
  const untilDay = localDay(end);
  const days = Math.round(
    (Date.parse(`${untilDay}T00:00:00Z`) - Date.parse(`${sinceDay}T00:00:00Z`)) / DAY_MS + 1,
  );
  return {
    startIso: start.toISOString(),
    endIso: end.toISOString(),
    window: { days, sinceDay, untilDay, timeZone: zone, hourly: period === 1 },
  };
}

/**
 * Aggregate raw ledger rows into the dashboard shape — the same rollup the
 * backend `GET /billing/usage` performs. Used as the offline fallback so the tab
 * still renders (e.g. signed-out demo on the stub wallet) when the fetch fails.
 */
function deriveUsage(
  entries: UsageEntry[],
  startMs: number,
  endMs: number,
  startIso: string,
  endIso: string,
): BillingUsageResponse {
  const inRange = entries.filter((entry) => {
    const at = new Date(entry.at).getTime();
    return at >= startMs && at <= endMs;
  });
  let billed = 0;
  let runs = 0;
  const perDay = new Map<string, { cents: number; runs: number }>();
  const perModel = new Map<string | null, { cents: number; runs: number }>();
  for (const entry of inRange) {
    if (entry.kind !== "run" || entry.cents >= 0) continue;
    const spent = -entry.cents;
    billed += spent;
    runs += 1;
    const day = localDay(new Date(entry.at));
    const dayTotal = perDay.get(day) ?? { cents: 0, runs: 0 };
    dayTotal.cents += spent;
    dayTotal.runs += 1;
    perDay.set(day, dayTotal);
    const model = perModel.get(entry.model) ?? { cents: 0, runs: 0 };
    model.cents += spent;
    model.runs += 1;
    perModel.set(entry.model, model);
  }
  return {
    start: startIso,
    end: endIso,
    billed_cents: billed,
    runs,
    by_day: [...perDay.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([date, value]) => ({ date, billed_cents: value.cents, runs: value.runs })),
    by_model: [...perModel.entries()]
      .sort(([, a], [, b]) => b.cents - a.cents)
      .map(([model, value]) => ({ model, cents: value.cents, runs: value.runs })),
    entries: inRange.slice(0, ENTRY_CAP),
  };
}

/**
 * Usage — the `usage` settings tab.
 *
 * The web account's cost and tokens in the same blocks as the local Usage tab (SKY-1360): the
 * period picker, the cost and token figures, the timeline, the share bar by type, the model
 * table and the totals. Data comes from the backend `GET /billing/usage` rollup; if a local read
 * fails the tab derives the spend client-side from the wallet's recent ledger so the surface
 * still renders. A failed web-account read shows an error instead.
 *
 * In Local mode the tab shows only `localPanel` (the CLI subscription panel
 * of SKY-341) and the mode switch: the CLI subscriptions, not Skynet's ledger,
 * limit local runs (SKY-571).
 */
export function UsageTab({ localPanel }: { localPanel?: React.ReactNode } = {}) {
  const { wallet } = useBalance();
  const { locale } = useLocale();
  const [period, setPeriod] = React.useState<UsagePeriod | "custom">(DEFAULT_PERIOD);
  const [customFrom, setCustomFrom] = React.useState<string | null>(null);
  const [customTo, setCustomTo] = React.useState<string | null>(null);
  const [data, setData] = React.useState<{
    response: BillingUsageResponse;
    window: UsagePeriodWindow;
    period: UsagePeriod | "custom";
  } | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [failed, setFailed] = React.useState(false);
  const [fellBack, setFellBack] = React.useState(false);
  const [startedAt, setStartedAt] = React.useState<number | null>(null);
  const reqId = React.useRef(0);

  const onCustomRange = React.useCallback((from: string | null, to: string | null) => {
    // The local tab caps a range at the same span, so both pickers behave alike.
    const [first, last] = clampSpan(from, to, MAX_SPAN_DAYS);
    setCustomFrom(first);
    setCustomTo(last);
    setPeriod("custom");
  }, []);

  const resources = useResourceMode();
  const source = resources.mode;
  // The side the figures on screen belong to; the other side's figures never show.
  const [dataSource, setDataSource] = React.useState(source);
  const swapping = useSourceSwap(source);
  const load = React.useCallback(() => {
    const { startIso, endIso, window } = periodBounds(period, customFrom, customTo);
    const id = ++reqId.current;
    setStartedAt(Date.now());
    setLoading(true);
    setFailed(false);
    setFellBack(false);
    getUsage(startIso, endIso, source, window.timeZone)
      .then((response) => {
        if (id !== reqId.current) return;
        setData({ response, window, period });
        setDataSource(source);
      })
      .catch(() => {
        if (id !== reqId.current) return;
        // The local wallet ledger cannot stand in for the web account's usage.
        if (source === "hosted" && hostedRunsAvailable()) {
          setData(null);
          setFailed(true);
        } else {
          const response = deriveUsage(
            wallet.usage,
            Date.parse(startIso),
            Date.parse(endIso),
            startIso,
            endIso,
          );
          setData({ response, window, period });
          setFellBack(true);
        }
        setDataSource(source);
      })
      .finally(() => {
        if (id === reqId.current) setLoading(false);
      });
  }, [period, customFrom, customTo, wallet.usage, source]);

  React.useEffect(() => {
    load();
  }, [load]);

  React.useEffect(() => onLinkChange(load), [load]);

  const view = React.useMemo(
    () => (data ? usageReport(data.response, data.window, msg("usage.model.unknown")) : null),
    [data],
  );

  const shown = view && !swapping && dataSource === source ? view : null;
  // A new visit starts on the default period, so only that answer helps its skeleton.
  useRememberedCount(
    MODELS_KEY,
    shown && !loading && data?.period === DEFAULT_PERIOD ? (shown.usage?.models.length ?? 0) : null,
  );
  const models = useSkeletonRows(MODELS_KEY, 37, 3);
  const wait = useWait({
    key: `billing-usage:${period}`,
    // A refresh or another range replaces the running read, so the time starts again.
    startedAt,
    active: source !== "local" && loading,
    // Only the web account's own answer tells how long its read takes.
    failed: failed || fellBack || source === "local",
  });

  if (source === "local") {
    return <div className="swap-in">{localPanel}</div>;
  }

  return (
    <div className="flex flex-col gap-4">
      <RangePicker
        range={period === "custom" ? "custom" : String(period)}
        customFrom={customFrom}
        customTo={customTo}
        // The picker shows `today - days` as the first day. A period of N days starts N - 1 days
        // back (today included); the past 24 hours start yesterday.
        presets={USAGE_PERIODS.map((days) => ({
          value: String(days),
          label: msg(`localUsage.period.${days}`),
          days: days === 1 ? 1 : days - 1,
        }))}
        maxSpanDays={MAX_SPAN_DAYS}
        onPreset={(value) => setPeriod(Number(value) as UsagePeriod)}
        onCustom={onCustomRange}
      />
      {failed && (
        <InlineErrorRow
          message={msg("usage.load_error")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("billing.wallet.retry")} loading={loading} onClick={load} />
          }
        />
      )}
      {(shown || !failed) && (
        <div className="relative">
          {shown ? (
            <TokenUsageBlocks
              usage={shown.usage}
              report={shown.report}
              color={SKYNET_COLOR}
              name={APP_NAME}
              locale={locale}
              loading={loading}
            />
          ) : (
            <TokenUsageSkeleton label={msg("share.loading")} name={APP_NAME} models={models} />
          )}
          <WaitProgress floating wait={wait} label={msg("share.loading")} />
        </div>
      )}
    </div>
  );
}
