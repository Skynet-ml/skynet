"use client";

import { useState, type ReactNode } from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import { Disclosure } from "@/shared/ui/disclosure";
import { EmptyState } from "@/shared/ui/empty-state";
import { CheckCircle, Clock, Cpu, FolderOpen, Package, Pulse, Tag } from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { ChartSkeleton, RowsSkeleton, SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Segmented } from "@/shared/ui/segmented";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { PairedFields } from "@/shared/ui/paired-may";
import { reportText } from "../lib/report";
import type { DiagnosticsData, HistoryWindow, LogLine } from "../types";
import { ComputerRows } from "./ComputerRows";
import { ProcessTable } from "./ProcessTable";
import { SlowStepsList } from "./SlowSteps";
import { HeavyTable } from "./HeavyTable";
import { UsageHistory } from "./UsageHistory";

const WINDOWS: HistoryWindow[] = [5, 15, 30, 60];
const MONITOR_ENDED = new Set(["degraded", "unavailable", "stopped"]);
const LEVEL_CLASS: Record<LogLine["level"], string> = {
  info: "text-muted-foreground",
  warning: "text-foreground",
  error: "text-destructive",
};

function Part({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3 border-t border-border/40 pt-4">
      <div className="flex min-h-8 flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm! font-medium!">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  );
}

function Logs({ logs, onOpenFolder }: { logs: LogLine[] | null; onOpenFolder: () => void }) {
  const [open, setOpen] = useState(false);
  const time = new Intl.DateTimeFormat(getActiveIntlLocale(), { timeStyle: "medium" });
  return (
    <section className="relative border-t border-border/40 pt-4">
      <div className="absolute end-0 top-5.5 pointer-coarse:top-4 lg:top-3">
        <PairedFields call="POST /local/engine/v1/diagnostics/openLogs">
          <TooltipButton tooltip={msg("diagnostics.open_folder")}>
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label={msg("diagnostics.open_folder")}
              onClick={onOpenFolder}
              className="text-muted-foreground hover:text-foreground"
            >
              <FolderOpen aria-hidden="true" />
            </Button>
          </TooltipButton>
        </PairedFields>
      </div>
      {logs === null ? (
        <p className="pe-10 text-sm text-muted-foreground">{msg("diagnostics.logs_unread")}</p>
      ) : (
        <Disclosure
          id="diagnostics-logs"
          label={msg("diagnostics.logs", { count: logs.length })}
          open={open}
          onOpenChange={setOpen}
        >
          {logs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{msg("diagnostics.no_logs")}</p>
          ) : (
            <ol
              dir="ltr"
              // A box that scrolls must take the keyboard focus, or the keys cannot scroll it.
              tabIndex={0}
              aria-label={msg("diagnostics.logs", { count: logs.length })}
              className="max-h-72 space-y-1 overflow-y-auto border border-border p-3 font-mono text-xs"
            >
              {logs.map((line) => (
                <li key={line.id} className="flex gap-3">
                  <time dateTime={line.at} className="shrink-0 text-muted-foreground tabular-nums">
                    {time.format(new Date(line.at))}
                  </time>
                  <span className={cn("min-w-0 break-words", LEVEL_CLASS[line.level])}>
                    {line.message}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </Disclosure>
      )}
    </section>
  );
}

function PanelSkeleton() {
  return (
    <SkeletonStatus>
      <div className="space-y-6">
        <RowsSkeleton rows={4} icon={14} end={96} rowClassName="flex items-center gap-2 py-1" />
        <RowsSkeleton rows={4} end={48} rowClassName="flex items-center gap-2 py-2" />
        <div className="grid gap-6 sm:grid-cols-2">
          <ChartSkeleton height={144} />
          <ChartSkeleton height={144} />
        </div>
      </div>
    </SkeletonStatus>
  );
}

/** What the chat service on this computer does now, and what went wrong. */
export function DiagnosticsPanel({
  data,
  failed = false,
  refreshing,
  historyWindow,
  onHistoryWindowChange,
  stopping,
  onRefresh,
  onStop,
  onOpenLogs,
  onRetryMonitor,
  retryingMonitor = false,
  onCopied,
}: {
  /** Null while the first answer loads, or when it failed. */
  data: DiagnosticsData | null;
  failed?: boolean;
  refreshing: boolean;
  historyWindow: HistoryWindow;
  onHistoryWindowChange: (minutes: HistoryWindow) => void;
  stopping: number[];
  onRefresh: () => void;
  onStop: (pid: number) => void;
  onOpenLogs: () => void;
  onRetryMonitor: () => void;
  retryingMonitor?: boolean;
  onCopied?: () => void;
}) {
  return (
    <section aria-labelledby="diagnostics-title" className="space-y-5">
      <div>
        <div className="flex min-h-8 items-center gap-1">
          <div className="min-w-0 flex-1">
            <SettingsHeading id="diagnostics-title" icon={Pulse}>
              {msg("diagnostics.title")}
            </SettingsHeading>
          </div>
          {data && (
            <TooltipButton tooltip={msg("diagnostics.copy_tip")}>
              <CopyButton
                text={reportText(data)}
                size="icon-sm"
                ariaLabel={msg("diagnostics.copy")}
                copiedAriaLabel={msg("diagnostics.copied")}
                onCopied={onCopied}
                className="text-muted-foreground hover:text-foreground"
              />
            </TooltipButton>
          )}
          {data && (
            <RetryIconButton
              label={msg("diagnostics.refresh")}
              loading={refreshing}
              loadingName="diagnostics"
              onClick={onRefresh}
            />
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          {data ? msg("diagnostics.checked", { time: formatRelativeTime(data.checkedAt) }) : msg("diagnostics.about")}
        </p>
      </div>
      {failed && (
        <InlineErrorRow
          title={msg("diagnostics.failed")}
          message={msg("diagnostics.failed_help")}
          action={
            <RetryIconButton label={msg("diagnostics.retry")} loading={refreshing} onClick={onRefresh} />
          }
        />
      )}
      {!data && !failed && <PanelSkeleton />}
      {data && (
        <>
          <InfoRows
            className="max-w-md text-sm"
            rows={[
              { icon: Tag, label: msg("diagnostics.version"), value: data.service.version, dir: "ltr" },
              { icon: Package, label: msg("diagnostics.system"), value: data.service.system, dir: "ltr" },
              ...(data.service.startedAt
                ? [
                    {
                      icon: Clock,
                      label: msg("diagnostics.started"),
                      value: formatRelativeTime(data.service.startedAt),
                    },
                  ]
                : []),
              { icon: Cpu, label: msg("diagnostics.service_pid"), value: String(data.service.pid) },
              ...(data.monitor
                ? [
                    {
                      icon: Pulse,
                      label: msg("diagnostics.monitor"),
                      value: [
                        msg(`diagnostics.monitor_${data.monitor.state}`),
                        ...(data.monitor.restarts
                          ? [msg("diagnostics.monitor_restarts", { count: data.monitor.restarts })]
                          : []),
                      ].join(" · "),
                    },
                  ]
                : []),
            ]}
          />
          <Part title={msg("diagnostics.processes")}>
            {data.processes.length ? (
              <ProcessTable processes={data.processes} stopping={stopping} onStop={onStop} />
            ) : (
              <p className="text-sm text-muted-foreground">{msg("diagnostics.no_processes")}</p>
            )}
          </Part>
          <Part
            title={msg("diagnostics.history")}
            action={
              <Segmented
                size="sm"
                square
                fitLabels
                label={msg("diagnostics.history")}
                value={String(historyWindow)}
                onChange={(value) => onHistoryWindowChange(Number(value) as HistoryWindow)}
                options={WINDOWS.map((minutes) => ({
                  value: String(minutes),
                  label: msg(`diagnostics.window_${minutes}`),
                }))}
              />
            }
          >
            {data.monitor && MONITOR_ENDED.has(data.monitor.state) && (
              <InlineErrorRow
                message={msg("diagnostics.monitor_ended")}
                action={
                  <PairedFields call="POST /local/engine/v1/diagnostics/retryMonitor">
                    <RetryIconButton
                      label={msg("diagnostics.monitor_retry")}
                      loading={retryingMonitor}
                      onClick={onRetryMonitor}
                    />
                  </PairedFields>
                }
              />
            )}
            <UsageHistory samples={data.samples} />
            {data.heavy.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-sm! font-medium!">{msg("diagnostics.heavy")}</h3>
                <HeavyTable processes={data.heavy} />
              </div>
            )}
          </Part>
          {data.computer && (
            <Part title={msg("diagnostics.computer")}>
              <ComputerRows computer={data.computer} />
            </Part>
          )}
          <Part title={msg("diagnostics.slow")}>
            <SlowStepsList steps={data.slowSteps} />
          </Part>
          <Part title={msg("diagnostics.errors")}>
            {data.errors === null ? (
              <p className="text-sm text-muted-foreground">{msg("diagnostics.errors_unread")}</p>
            ) : data.errors.length === 0 ? (
              <EmptyState
                variant="compact"
                icon={CheckCircle}
                title={msg("diagnostics.no_errors")}
                description={msg("diagnostics.no_errors_help")}
              />
            ) : (
              <ul className="divide-y divide-border/40">
                {data.errors.map((item) => (
                  <li key={item.id} className="py-2 text-sm">
                    <p className="[overflow-wrap:anywhere]">
                      <bdi>{item.message}</bdi>
                    </p>
                    <p className="text-xs text-muted-foreground tabular-nums">
                      {msg("diagnostics.error_times", {
                        count: item.count,
                        time: formatRelativeTime(item.lastAt),
                      })}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Part>
          <Logs logs={data.logs} onOpenFolder={onOpenLogs} />
        </>
      )}
    </section>
  );
}
