"use client";

import { ProgressBar } from "@/shared/ui/progress-bar";
import { useMemo } from "react";
import { useTableSort } from "@/shared/hooks/use-table-sort";
import {
  TableBody,
  TableCell,
  TableHeader,
  TableInline,
  TableRow,
} from "@/shared/ui/primitives/table";
import type { TableCollapse } from "@/shared/ui/primitives/table";
import { ColumnHeader, useColumnFilters, useColumnResize } from "@/shared/ui/excel-filter";
import { EmptyRow, TableFrame, Toolbar, sortRows } from "@/shared/ui/sortable-table";
import { formatElapsed, modelDisplayName, shareText } from "@/shared/lib";
import type { DashboardAnalyticsJob } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { TERMS } from "@/shared/lib/terms";
import { cn } from "@/shared/lib/utils";
import type { OptimizerRow } from "../lib/transform-chart-data";

const ROW_CLASS =
  "group cursor-pointer border-border/30 transition-colors duration-150 hover:bg-muted/50 focus-visible:outline-none focus-visible:bg-muted/50";

function pointsText(value: number | null | undefined): string {
  if (value == null) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(1)}%`;
}

function pointsClass(value: number | null | undefined): string {
  if (value == null || value === 0) return "";
  return value > 0 ? "text-[var(--success)]" : "text-[var(--danger)]";
}

// Leaderboard rows carry the raw metric delta; ratio-scale metrics (|delta| <= 1)
// are shown in percentage points like every other improvement figure here.
function improvementPoints(delta: number | null | undefined): number | null {
  if (delta == null) return null;
  return Math.abs(delta) <= 1 ? delta * 100 : delta;
}

type OptimizerKey = keyof OptimizerRow;

const OPTIMIZER_WIDTHS: Partial<Record<OptimizerKey, number>> = {
  name: 200,
  count: 104,
  share: 90,
  successRate: 110,
  avgImprovement: 120,
  avgRuntimeMinutes: 120,
};

/**
 * Optimizer comparison on the shared table stack: sortable/filterable
 * headers, resizable columns and export, matching the optimizations table.
 * Clicking a row narrows the dashboard to that optimizer.
 */
export function OptimizerTable({
  rows,
  onSelect,
}: {
  rows: OptimizerRow[];
  onSelect: (name: string) => void;
}) {
  const { sortKey, sortDir, toggleSort } = useTableSort<OptimizerKey>("count", "desc");
  const columnFilters = useColumnFilters();
  const resize = useColumnResize();
  const { filters, setColumnFilter, openFilter, setOpenFilter } = columnFilters;

  const nameOptions = useMemo(
    () =>
      rows
        .map((r) => ({ value: r.name, label: r.name }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [rows],
  );

  const visible = useMemo(() => {
    const active = filters.name;
    const kept = active && active.size > 0 ? rows.filter((r) => active.has(r.name)) : rows;
    return sortRows(kept, sortKey, sortDir);
  }, [rows, filters, sortKey, sortDir]);

  const header = (
    label: string,
    key: OptimizerKey,
    filterable = false,
    collapse?: TableCollapse,
  ) => (
    <ColumnHeader
      label={label}
      sortKey={key}
      currentSort={sortKey}
      sortDir={sortDir}
      onSort={toggleSort}
      filterCol={filterable ? key : undefined}
      filterOptions={filterable ? nameOptions : undefined}
      filters={filterable ? filters : undefined}
      onFilter={filterable ? setColumnFilter : undefined}
      openFilter={openFilter}
      setOpenFilter={setOpenFilter}
      width={resize.widths[key] ?? OPTIMIZER_WIDTHS[key]}
      onResize={resize.setColumnWidth}
      collapse={collapse}
      align="start"
    />
  );

  const labels = {
    name: TERMS.optimizer,
    count: msg("dashboard.analytics.runs"),
    share: msg("dashboard.analytics.col_share"),
    successRate: msg("auto.features.dashboard.components.analyticstab.4"),
    avgImprovement: msg("auto.features.dashboard.components.analyticstab.8"),
    avgRuntimeMinutes: msg("auto.features.dashboard.components.analyticstab.11"),
  };

  return (
    <div>
      <Toolbar
        count={visible.length}
        filters={columnFilters}
        resize={resize}
        exportData={() => ({
          columns: [
            "optimizer",
            "runs",
            "share_pct",
            "success_rate_pct",
            "avg_improvement_pts",
            "avg_runtime_minutes",
          ],
          rows: visible.map((r) => ({
            optimizer: r.name,
            runs: r.count,
            share_pct: r.share,
            success_rate_pct: r.successRate,
            avg_improvement_pts: r.avgImprovement,
            avg_runtime_minutes: r.avgRuntimeMinutes,
          })),
          filename: "optimizers",
        })}
      />
      <TableFrame>
        <TableHeader>
          <TableRow>
            {header(labels.name, "name", true)}
            {header(labels.count, "count")}
            {header(labels.share, "share", false, "lg")}
            {header(labels.successRate, "successRate", false, "sm")}
            {header(labels.avgImprovement, "avgImprovement")}
            {header(labels.avgRuntimeMinutes, "avgRuntimeMinutes", false, "md")}
          </TableRow>
        </TableHeader>
        <TableBody className="transition-opacity duration-200">
          {visible.length === 0 && <EmptyRow colSpan={6} />}
          {visible.map((row, idx) => (
            <TableRow
              key={row.name}
              tabIndex={0}
              className={ROW_CLASS}
              style={{ animation: `fadeSlideIn 0.25s ease-out ${idx * 0.03}s both` }}
              onClick={() => onSelect(row.name)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect(row.name);
                }
              }}
            >
              <TableCell className="px-2 font-medium" data-label={labels.name}>
                <div className="flex min-w-0 items-center gap-2">
                  <span className="truncate" dir="ltr">
                    {row.name}
                  </span>
                  <TableInline at="sm" dir="ltr" title={labels.successRate}>
                    {Math.round(row.successRate)}%
                  </TableInline>
                  <TableInline at="md" dir="ltr">
                    {row.avgRuntimeMinutes == null
                      ? "—"
                      : formatElapsed(row.avgRuntimeMinutes * 60)}
                  </TableInline>
                </div>
              </TableCell>
              <TableCell className="px-2 tabular-nums font-semibold" data-label={labels.count}>
                {row.count}
              </TableCell>
              <TableCell className="px-2" data-label={labels.share} collapse="lg">
                <div className="flex items-center gap-2" dir="ltr">
                  <ProgressBar
                    value={row.share}
                    color="var(--color-chart-2)"
                    className="w-16"
                    aria-hidden
                  />
                  <span className="text-[0.6875rem] tabular-nums text-muted-foreground">
                    {shareText(row.share)}%
                  </span>
                </div>
              </TableCell>
              <TableCell
                className="px-2 tabular-nums"
                data-label={labels.successRate}
                collapse="sm"
              >
                {Math.round(row.successRate)}%
              </TableCell>
              <TableCell
                className={cn("px-2 tabular-nums font-medium", pointsClass(row.avgImprovement))}
                data-label={labels.avgImprovement}
                dir="ltr"
              >
                {pointsText(row.avgImprovement)}
              </TableCell>
              <TableCell
                className="px-2 tabular-nums"
                data-label={labels.avgRuntimeMinutes}
                dir="ltr"
                collapse="md"
              >
                {row.avgRuntimeMinutes == null ? "—" : formatElapsed(row.avgRuntimeMinutes * 60)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </TableFrame>
    </div>
  );
}

type LeaderRow = {
  optimization_id: string;
  rank: number;
  name: string;
  optimizer_name: string;
  model_name: string;
  improvement: number | null;
  elapsed_seconds: number | null;
  created_at: string | null;
};

type LeaderKey = keyof Omit<LeaderRow, "optimization_id">;

const LEADER_WIDTHS: Partial<Record<LeaderKey, number>> = {
  rank: 48,
  name: 200,
  optimizer_name: 120,
  model_name: 160,
  improvement: 110,
  elapsed_seconds: 100,
  created_at: 110,
};

/**
 * Best-improvement leaderboard on the shared table stack. Rank is fixed to
 * the server order (best first); sort and per-column filters apply on top.
 * Clicking a row opens the run.
 */
export function Leaderboard({
  jobs,
  onOpenJob,
}: {
  jobs: DashboardAnalyticsJob[];
  onOpenJob: (optimizationId: string) => void;
}) {
  const locale = getActiveIntlLocale();
  const { sortKey, sortDir, toggleSort } = useTableSort<LeaderKey>("rank", "asc");
  const columnFilters = useColumnFilters();
  const resize = useColumnResize();
  const { filters, setColumnFilter, openFilter, setOpenFilter } = columnFilters;

  const rows = useMemo<LeaderRow[]>(
    () =>
      jobs.map((job, i) => ({
        optimization_id: job.optimization_id,
        rank: i + 1,
        name: job.name || "",
        optimizer_name: job.optimizer_name ?? "",
        model_name: job.model_name ?? "",
        improvement: improvementPoints(job.metric_improvement),
        elapsed_seconds: job.elapsed_seconds ?? null,
        created_at: job.created_at ?? null,
      })),
    [jobs],
  );

  const options = useMemo(() => {
    const unique = (key: "optimizer_name" | "model_name", labelFn?: (v: string) => string) =>
      [...new Set(rows.map((r) => r[key]))]
        .filter(Boolean)
        .sort()
        .map((v) => ({ value: v, label: labelFn ? labelFn(v) : v }));
    return {
      optimizer_name: unique("optimizer_name"),
      model_name: unique("model_name", modelDisplayName),
    };
  }, [rows]);

  const visible = useMemo(() => {
    const kept = rows.filter((r) =>
      (["optimizer_name", "model_name"] as const).every((col) => {
        const active = filters[col];
        return !active || active.size === 0 || active.has(r[col]);
      }),
    );
    return sortRows(kept, sortKey, sortDir);
  }, [rows, filters, sortKey, sortDir]);

  const header = (
    label: string,
    key: LeaderKey,
    filterCol?: "optimizer_name" | "model_name",
    collapse?: TableCollapse,
  ) => (
    <ColumnHeader
      label={label}
      sortKey={key}
      currentSort={sortKey}
      sortDir={sortDir}
      onSort={toggleSort}
      filterCol={filterCol}
      filterOptions={filterCol ? options[filterCol] : undefined}
      filters={filterCol ? filters : undefined}
      onFilter={filterCol ? setColumnFilter : undefined}
      openFilter={openFilter}
      setOpenFilter={setOpenFilter}
      width={resize.widths[key] ?? LEADER_WIDTHS[key]}
      onResize={resize.setColumnWidth}
      collapse={collapse}
      align="start"
    />
  );

  const labels = {
    rank: "#",
    name: msg("dashboard.analytics.col_name"),
    optimizer_name: TERMS.optimizer,
    model_name: TERMS.model,
    improvement: TERMS.scoreImprovement,
    elapsed_seconds: msg("auto.features.dashboard.components.analyticstab.11"),
    created_at: msg("dashboard.analytics.col_date"),
  };

  return (
    <div>
      <Toolbar
        count={visible.length}
        filters={columnFilters}
        resize={resize}
        exportData={() => ({
          columns: [
            "rank",
            "optimization_id",
            "name",
            "optimizer",
            "model",
            "improvement_pts",
            "elapsed_seconds",
            "created_at",
          ],
          rows: visible.map((r) => ({
            rank: r.rank,
            optimization_id: r.optimization_id,
            name: r.name,
            optimizer: r.optimizer_name,
            model: r.model_name,
            improvement_pts: r.improvement,
            elapsed_seconds: r.elapsed_seconds,
            created_at: r.created_at,
          })),
          filename: "leaderboard",
        })}
      />
      <TableFrame>
        <TableHeader>
          <TableRow>
            {header(labels.rank, "rank")}
            {header(labels.name, "name")}
            {header(labels.optimizer_name, "optimizer_name", "optimizer_name", "sm")}
            {header(labels.model_name, "model_name", "model_name", "md")}
            {header(labels.improvement, "improvement")}
            {header(labels.elapsed_seconds, "elapsed_seconds", undefined, "lg")}
            {header(labels.created_at, "created_at", undefined, "lg")}
          </TableRow>
        </TableHeader>
        <TableBody className="transition-opacity duration-200">
          {visible.length === 0 && <EmptyRow colSpan={7} />}
          {visible.map((row, idx) => (
            <TableRow
              key={row.optimization_id}
              tabIndex={0}
              aria-label={msg("dashboard.analytics.open_job")}
              className={ROW_CLASS}
              style={{ animation: `fadeSlideIn 0.25s ease-out ${idx * 0.03}s both` }}
              onClick={() => onOpenJob(row.optimization_id)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onOpenJob(row.optimization_id);
                }
              }}
            >
              <TableCell
                className="px-2 tabular-nums text-muted-foreground"
                data-label={labels.rank}
              >
                {row.rank}
              </TableCell>
              <TableCell
                className="max-w-[16rem] px-2 font-medium @max-[44rem]/table:max-w-none"
                title={row.name || undefined}
                data-label={labels.name}
              >
                <div className="flex min-w-0 items-center gap-2">
                  <span className="truncate">
                    {row.name || <span dir="ltr">{row.optimization_id.slice(0, 8)}…</span>}
                  </span>
                  {row.optimizer_name && (
                    <TableInline at="sm" dir="ltr">
                      {row.optimizer_name}
                    </TableInline>
                  )}
                  {row.model_name && (
                    <TableInline at="md" dir="ltr" className="font-mono">
                      {modelDisplayName(row.model_name)}
                    </TableInline>
                  )}
                  {row.elapsed_seconds != null && (
                    <TableInline at="lg" dir="ltr">
                      {formatElapsed(row.elapsed_seconds)}
                    </TableInline>
                  )}
                  {row.created_at && (
                    <TableInline at="lg">
                      {new Date(row.created_at).toLocaleDateString(locale, {
                        day: "numeric",
                        month: "short",
                        year: "numeric",
                      })}
                    </TableInline>
                  )}
                </div>
              </TableCell>
              <TableCell
                className="px-2"
                data-label={labels.optimizer_name}
                dir="ltr"
                collapse="sm"
              >
                {row.optimizer_name || "—"}
              </TableCell>
              <TableCell
                className="max-w-[12rem] truncate px-2 font-mono text-xs"
                dir="ltr"
                title={row.model_name || undefined}
                data-label={labels.model_name}
                collapse="md"
              >
                {row.model_name ? modelDisplayName(row.model_name) : "—"}
              </TableCell>
              <TableCell
                className={cn("px-2 tabular-nums font-semibold", pointsClass(row.improvement))}
                dir="ltr"
                data-label={labels.improvement}
              >
                {pointsText(row.improvement)}
              </TableCell>
              <TableCell
                className="px-2 tabular-nums"
                dir="ltr"
                data-label={labels.elapsed_seconds}
                collapse="lg"
              >
                {row.elapsed_seconds == null ? "—" : formatElapsed(row.elapsed_seconds)}
              </TableCell>
              <TableCell
                className="whitespace-nowrap px-2 tabular-nums"
                data-label={labels.created_at}
                collapse="lg"
              >
                {row.created_at
                  ? new Date(row.created_at).toLocaleDateString(locale, {
                      day: "numeric",
                      month: "short",
                      year: "numeric",
                    })
                  : "—"}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </TableFrame>
    </div>
  );
}
