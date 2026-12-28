"use client";

import { AnimatedNumber } from "@/shared/ui/motion";
import { StorageUsageBar } from "@/shared/ui/progress-bar";
import { Fragment, type ReactElement, type ReactNode } from "react";
import Link from "next/link";
import { CaretRight, Coins, Database } from "@/shared/ui/icons";
import { formatCentsUsd, LinkAccountPrompt, useBalance } from "@/features/billing";
import { datasetHref } from "@/features/artifacts";
import { useSettingsActions } from "@/features/settings";
import { useHostedFeaturesAvailable } from "@/shared/hooks/use-hosted-features";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { formatBytes, signedAmount } from "@/shared/lib/formatters";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { Skeleton } from "@/shared/ui/skeleton";
import { waitText } from "@/shared/ui/wait-progress";
import { useWorkspaceSummary } from "../hooks/use-workspace-summary";

/** Chrome shared by the workspace sections: icon tile, title, count, body. */
function WorkspaceSection({
  icon,
  title,
  count,
  href,
  onOpen,
  children,
}: {
  icon: ReactNode;
  title: string;
  count?: number;
  href?: string;
  onOpen?: () => void;
  children: ReactNode;
}) {
  const header = (
    <span className="flex w-full min-w-0 items-center gap-2">
      <span className="flex shrink-0 items-center justify-center text-muted-foreground">
        {icon}
      </span>
      <span className="truncate text-xs font-semibold text-foreground">{title}</span>
      {count !== undefined && (
        <span className="text-xs font-medium text-muted-foreground tabular-nums">{count}</span>
      )}
      <CaretRight
        aria-hidden="true"
        className="ms-auto size-3.5 shrink-0 text-muted-foreground/40 transition-[color,transform] duration-150 group-hover/ws:translate-x-0.5 group-hover/ws:text-primary rtl:rotate-180 rtl:group-hover/ws:-translate-x-0.5"
      />
    </span>
  );
  return (
    <div className="group/ws min-w-0 p-4 sm:p-5 lg:flex-1">
      {href ? (
        <Link
          href={href}
          className="flex min-h-[44px] items-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0"
        >
          {header}
        </Link>
      ) : (
        <button
          type="button"
          onClick={onOpen}
          className="flex min-h-[44px] w-full cursor-pointer items-center rounded-md text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0"
        >
          {header}
        </button>
      )}
      <div className="mt-3 flex flex-col gap-1.5">{children}</div>
    </div>
  );
}

function ItemRow({ href, name, meta }: { href: string; name: string; meta: string }) {
  return (
    <Link
      href={href}
      className="flex min-h-[44px] items-center justify-between gap-3 rounded-md text-xs hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0"
    >
      <span
        className="min-w-0 truncate text-foreground/80 hover:underline underline-offset-2"
        dir="auto"
      >
        {name}
      </span>
      <span className="shrink-0 text-muted-foreground tabular-nums">{meta}</span>
    </Link>
  );
}

function EmptyHint({ text }: { text: string }) {
  return <p className="text-xs text-muted-foreground">{text}</p>;
}

function SectionDivider() {
  return (
    <div
      aria-hidden="true"
      className="mx-4 h-px shrink-0 bg-border/50 lg:mx-0 lg:my-4 lg:h-auto lg:w-px"
    />
  );
}

// Header and item rows are links/buttons, which take a 44px floor below lg and
// on any coarse pointer (globals.css), so their bones reserve the same height.
const TAP_ROW_CLASS = "min-h-[44px] lg:min-h-0 any-pointer-coarse:min-h-[44px]";

function RowSkeleton({ nameWidth, link = false }: { nameWidth: number; link?: boolean }) {
  return (
    <div className={cn("flex items-center justify-between gap-3 text-xs", link && TAP_ROW_CLASS)}>
      <Skeleton width={nameWidth} height={12} />
      <Skeleton width={40} height={12} />
    </div>
  );
}

/** Section silhouette at the loaded geometry: icon tile, title, count, body. */
function SectionSkeleton({ count, children }: { count?: boolean; children: ReactNode }) {
  return (
    <div aria-hidden="true" className="min-w-0 p-4 sm:p-5 lg:flex-1">
      <div className={cn("flex items-center gap-2 text-xs", TAP_ROW_CLASS)}>
        <Skeleton width={14} height={14} borderRadius={4} />
        <Skeleton width={104} height={12} />
        {count && <Skeleton width={16} height={12} />}
        <Skeleton
          width={14}
          height={14}
          borderRadius={4}
          containerClassName="ms-auto flex leading-none"
        />
      </div>
      <div className="mt-3 flex flex-col gap-1.5">{children}</div>
    </div>
  );
}

const DATASETS_KEY = "dashboard:strip-datasets";
const ACTIVITY_KEY = "dashboard:strip-activity";
const boneWidth = (row: number) => 148 - (row % 3) * 26;

/** The line an empty section shows in place of its rows. */
function HintSkeleton() {
  return (
    <div className="text-xs">
      <Skeleton width={148} height={12} />
    </div>
  );
}

function BalanceSectionSkeleton() {
  const rows = useSkeletonRows(ACTIVITY_KEY, 18, 3);
  return (
    <SectionSkeleton>
      <div className="text-xl leading-none">
        <Skeleton width={64} height={20} />
      </div>
      {Array.from({ length: rows }, (_, i) => (
        <RowSkeleton key={i} nameWidth={boneWidth(i)} />
      ))}
      {rows === 0 && !isLocalMode() && <HintSkeleton />}
    </SectionSkeleton>
  );
}

function UsageRowSkeleton() {
  return (
    <div aria-hidden="true" className="mt-1 flex items-center gap-2 text-[0.6875rem]">
      {!isLocalMode() && <Skeleton height={4} borderRadius={999} containerClassName="flex-1" />}
      <Skeleton width={96} height={11} />
    </div>
  );
}

function DatasetsSectionSkeleton() {
  const datasets = useSkeletonRows(DATASETS_KEY, 18, 2);
  return (
    <SectionSkeleton count>
      {Array.from({ length: datasets }, (_, i) => (
        <RowSkeleton key={i} nameWidth={boneWidth(i)} link />
      ))}
      {datasets === 0 && <HintSkeleton />}
      <UsageRowSkeleton />
    </SectionSkeleton>
  );
}

/** The storage scan can be long; its progress takes the one line the meter will use. */
function UsageProgress({ wait }: { wait: Wait }) {
  const { percent, time } = waitText(wait);
  const text = percent ? `${percent} · ${time}` : time;
  const label = msg("dashboard.workspace.storage.loading");
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={wait.fraction === null ? undefined : Math.floor(wait.fraction * 100)}
      aria-valuetext={text}
      className="mt-1 flex items-center justify-between gap-2 text-[0.6875rem] text-muted-foreground"
    >
      <span className="min-w-0 truncate">{label}</span>
      <span className="shrink-0 tabular-nums">{text}</span>
    </div>
  );
}

/** Loading band at the loaded geometry; the dashboard skeleton reuses it so the two never drift. */
export function WorkspaceStripSkeleton() {
  const hostedAvailable = useHostedFeaturesAvailable();
  return (
    <div className="flex flex-col border-t border-border/50 first:border-t-0 lg:flex-row lg:items-stretch">
      <DatasetsSectionSkeleton />
      {hostedAvailable && (
        <>
          <SectionDivider />
          <BalanceSectionSkeleton />
        </>
      )}
    </div>
  );
}

/**
 * The workspace band of the dashboard's summary card (rendered under the
 * KPI band), surfacing the surfaces the run-centric dashboard predates:
 * the dataset library (with its storage meter) and the wallet balance, as
 * divider-separated sections. Every section is one cheap, mostly-cached call.
 * The storage meter fills in later. The band renders nothing for a section
 * whose fetch failed rather than blocking the page. While a fetch is in flight
 * the band shows section skeletons at the loaded geometry, so values fill in
 * place instead of the strip popping in.
 */
export function WorkspaceStrip() {
  const { datasets, loading, usage, usageLoading } = useWorkspaceSummary();
  const usageWait = useWait({
    key: "dashboard-storage",
    active: usageLoading,
    failed: !usageLoading && usage === null,
  });
  const { shownWallet, shown } = useBalance();
  const activity = shownWallet?.usage ?? [];
  const walletLoading = shown.loading;
  const { openTo } = useSettingsActions();
  const hostedAvailable = useHostedFeaturesAvailable();
  const locale = getActiveIntlLocale();

  useRememberedCount(DATASETS_KEY, !loading && datasets ? datasets.recent.length : null);
  useRememberedCount(ACTIVITY_KEY, shownWallet ? Math.min(activity.length, 3) : null);

  const usagePct = usage
    ? Math.min(100, Math.round((usage.used_bytes / Math.max(1, usage.quota_bytes)) * 100))
    : 0;

  // The Mac app has no storage budget, so it shows only the used bytes (SKY-1187).
  const showQuota = !isLocalMode();
  const sections: ReactElement[] = [];
  if (loading) {
    sections.push(<DatasetsSectionSkeleton key="datasets" />);
  } else if (datasets) {
    sections.push(
      <WorkspaceSection
        key="datasets"
        icon={<Database className="size-3.5" aria-hidden="true" />}
        title={msg("dashboard.workspace.datasets.title")}
        count={datasets.total}
        href={datasetHref(null)}
      >
        {datasets.recent.length === 0 ? (
          <EmptyHint text={msg("dashboard.workspace.datasets.cta")} />
        ) : (
          datasets.recent.map((d) => (
            <ItemRow
              key={d.id}
              href={datasetHref(d.id)}
              name={d.name}
              meta={formatMsg("datasets.count.rows", { count: d.row_count.toLocaleString(locale) })}
            />
          ))
        )}
        {usageLoading && (usageWait ? <UsageProgress wait={usageWait} /> : <UsageRowSkeleton />)}
        {usage && (
          <div className="mt-1 flex items-center gap-2">
            {showQuota && (
              <StorageUsageBar
                value={usagePct}
                over={usage.used_bytes > usage.quota_bytes}
                size="sm"
                className="w-auto flex-1"
                aria-label={formatMsg("storage.quota.usage", {
                  used: formatBytes(usage.used_bytes),
                  total: formatBytes(usage.quota_bytes),
                })}
              />
            )}
            <span
              className="shrink-0 text-[0.6875rem] text-muted-foreground tabular-nums"
              dir="ltr"
            >
              {formatBytes(usage.used_bytes)}
              {showQuota && ` / ${formatBytes(usage.quota_bytes)}`}
            </span>
          </div>
        )}
      </WorkspaceSection>,
    );
  }
  // The local build runs on the user's own keys and host CLI; there is nothing to fund.
  const showFundHint = !isLocalMode();
  // An unlinked Mac app has no wallet, so the strip leaves the balance tile out.
  if (hostedAvailable && walletLoading) {
    sections.push(<BalanceSectionSkeleton key="balance" />);
  } else if (hostedAvailable) {
    sections.push(
      <WorkspaceSection
        key="balance"
        icon={<Coins className="size-3.5" aria-hidden="true" />}
        title={msg("dashboard.workspace.balance.title")}
        onOpen={() => openTo("billing")}
      >
        {shown.linkNeeded ? (
          <LinkAccountPrompt />
        ) : (
          <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
            <span
              dir="auto"
              className="text-xl font-bold leading-none tracking-tight text-foreground tabular-nums"
            >
              {shown.hosted && !shown.available ? (
                "—"
              ) : (
                <AnimatedNumber
                  value={shown.totalCents}
                  format={(value) => formatCentsUsd(value, locale)}
                />
              )}
            </span>
          </div>
        )}
        {activity.length === 0 ? (
          <>{showFundHint && <EmptyHint text={msg("dashboard.workspace.balance.cta")} />}</>
        ) : (
          activity.slice(0, 3).map((entry) => (
            <div key={entry.id} className="flex items-baseline justify-between gap-3 text-xs">
              <span className="min-w-0 truncate text-foreground/80" dir="auto">
                {entry.label}
              </span>
              <span
                className={cn(
                  "shrink-0 tabular-nums",
                  entry.cents > 0 ? "text-[var(--success)]" : "text-muted-foreground",
                )}
              >
                {signedAmount(entry.cents, formatCentsUsd(entry.cents, locale))}
              </span>
            </div>
          ))
        )}
      </WorkspaceSection>,
    );
  }
  if (sections.length === 0) return null;

  return (
    <div className="flex flex-col border-t border-border/50 first:border-t-0 lg:flex-row lg:items-stretch">
      {sections.map((section, i) => (
        <Fragment key={section.key}>
          {i > 0 && <SectionDivider />}
          {section}
        </Fragment>
      ))}
    </div>
  );
}
