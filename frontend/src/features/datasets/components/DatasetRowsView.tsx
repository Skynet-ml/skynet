"use client";
import { clipText } from "@/shared/lib/clip-text";
import { notifyCopied } from "@/shared/lib/notify";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { screenRows, useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import * as React from "react";
import { useTableSort } from "@/shared/hooks/use-table-sort";
import { toast } from "react-toastify";
import { Tray } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/shared/ui/primitives/table";
import {
  ColumnHeader,
  ResetColumnsButton,
  ResetFiltersButton,
  useColumnFilters,
  useColumnResize,
} from "@/shared/ui/excel-filter";
import { EmptyState } from "@/shared/ui/empty-state";
import { ExportTableMenu } from "@/shared/ui/export-table-menu";
import { FadeIn } from "@/shared/ui/motion";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { ParsedDataset } from "@/shared/lib/parse-dataset";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { DatasetRowReader } from "./DatasetRowReader";
import { cellText, formatCount, isImageDataUri } from "./dataset-cells";
const RENDER_ROW_CAP = 200;

export function DatasetRowsView({
  rows,
  filename,
  readerIndex,
  setReaderIndex,
  toolbarLeading,
  toolbarActions,
  emptyTitle,
  bones,
  remember = false,
}: {
  rows: Pick<ParsedDataset, "columns" | "rows"> | null;
  filename?: string;
  /** Shown at the start of the toolbar row, opposite the actions. */
  toolbarLeading?: React.ReactNode;
  toolbarActions?: React.ReactNode;
  /** Replaces the generic "no rows" message when the dataset itself is empty. */
  emptyTitle?: string;
  /** This dataset's own counts for the loading table, when known; else the last shown table's. */
  bones?: { columns: number; rows: number } | null;
  /** Keep the size of this table for the next one that loads without `bones`. */
  remember?: boolean;
  readerIndex: number | null;
  setReaderIndex: React.Dispatch<React.SetStateAction<number | null>>;
}) {
  const colFilters = useColumnFilters();
  const colResize = useColumnResize();
  const { sortKey, sortDir, toggleSort, resetSort } = useTableSort<string>("");
  const { clearAll: clearFilters } = colFilters;
  const { resetAll: resetWidths } = colResize;

  React.useEffect(() => {
    setReaderIndex(null);
    resetSort();
    clearFilters();
    resetWidths();
  }, [rows, setReaderIndex, resetSort, clearFilters, resetWidths]);
  const columns = rows?.columns ?? [];
  const allRows = React.useMemo(() => rows?.rows ?? [], [rows]);

  const filtered = React.useMemo(() => {
    let result = allRows.filter((r) => {
      for (const [col, allowed] of Object.entries(colFilters.filters)) {
        if (allowed.size === 0) continue;
        if (!allowed.has(cellText(r[col]))) return false;
      }
      return true;
    });
    if (sortKey) {
      const collLocale = getActiveIntlLocale();
      result = [...result].sort((a, b) => {
        const cmp = cellText(a[sortKey]).localeCompare(cellText(b[sortKey]), collLocale, {
          numeric: true,
        });
        return sortDir === "asc" ? cmp : -cmp;
      });
    }
    return result;
  }, [allRows, colFilters.filters, sortKey, sortDir]);

  // Only the open dropdown reads its options, so build just that column's
  // list instead of deduping and sorting every column on each load.
  const openFilterCol = colFilters.openFilter;
  const filterOptions = React.useMemo(() => {
    const opts: Record<string, Array<{ value: string; label: string }>> = {};
    if (openFilterCol && columns.includes(openFilterCol)) {
      const vals = [...new Set(allRows.map((r) => cellText(r[openFilterCol])))]
        .filter(Boolean)
        .sort();
      opts[openFilterCol] = vals.map((v) => ({
        value: v,
        label: v.length > 40 ? `${v.slice(0, 40)}…` : v,
      }));
    }
    return opts;
  }, [allRows, columns, openFilterCol]);

  const copyValue = React.useCallback((text: string) => {
    if (!text) return;
    navigator.clipboard
      .writeText(text)
      .then(notifyCopied)
      .catch(() => toast.error(msg("clipboard.copy_failed")));
  }, []);

  // A cell's single click copies its value, but the same spot double-clicked
  // opens the row reader — so the copy waits long enough to know no second
  // click is coming, and the double-click handler cancels it.
  const pendingCopy = React.useRef<number | null>(null);
  const cancelPendingCopy = React.useCallback(() => {
    if (pendingCopy.current !== null) {
      window.clearTimeout(pendingCopy.current);
      pendingCopy.current = null;
    }
  }, []);
  const scheduleCellCopy = React.useCallback(
    (text: string) => {
      cancelPendingCopy();
      pendingCopy.current = window.setTimeout(() => {
        pendingCopy.current = null;
        copyValue(text);
      }, 250);
    },
    [cancelPendingCopy, copyValue],
  );
  React.useEffect(() => cancelPendingCopy, [cancelPendingCopy]);

  const lastColumns = useSkeletonRows("dataset-rows:columns", 1, 4);
  const lastRows = useSkeletonRows("dataset-rows:rows", 37, 8);
  const boneColumns = Math.min(bones?.columns ?? lastColumns, 8);
  const boneRows = bones ? Math.min(bones.rows, screenRows(37)) : lastRows;
  useRememberedCount("dataset-rows:columns", remember && columns.length > 0 ? columns.length : null);
  useRememberedCount("dataset-rows:rows", remember && allRows.length > 0 ? allRows.length : null);

  const readerRow = readerIndex === null ? null : (filtered[readerIndex] ?? null);

  const stepReader = React.useCallback(
    (delta: number) => {
      setReaderIndex((cur) => {
        if (cur === null) return cur;
        const next = cur + delta;
        return next < 0 || next >= filtered.length ? cur : next;
      });
    },
    [filtered.length, setReaderIndex],
  );

  return (
    <>
      {readerRow !== null && readerIndex !== null ? (
        <DatasetRowReader
          columns={columns}
          row={readerRow}
          index={readerIndex}
          total={filtered.length}
          onStep={stepReader}
          onClose={() => setReaderIndex(null)}
        />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden px-4 py-4 sm:px-6">
          {rows === null && (boneColumns === 0 || boneRows === 0) ? (
            <SkeletonStatus label={msg("datasets.detail.loading")} className="py-8">
              <EmptyState
                variant="list"
                icon={IconBone}
                title={<TextBone>{emptyTitle ?? msg("datasets.detail.rows_empty")}</TextBone>}
              />
            </SkeletonStatus>
          ) : rows === null ? (
            <SkeletonStatus
              label={msg("datasets.detail.loading")}
              className="min-h-0 flex-1 overflow-hidden"
            >
              {/* The real leading text and actions are known already; only the export waits for rows. */}
              <div className="mb-2 flex min-h-[44px] items-center justify-end gap-3 max-lg:[&_button]:size-[44px] lg:min-h-0">
                {toolbarLeading && (
                  <div className="me-auto min-w-0 truncate text-sm text-muted-foreground">
                    {toolbarLeading}
                  </div>
                )}
                <div className="flex items-center gap-2 shrink-0">
                  <div className="flex size-8 items-center justify-center max-lg:size-[44px] any-pointer-coarse:size-[44px]">
                    <Skeleton width={17} height={17} containerClassName="flex leading-none" />
                  </div>
                  {toolbarActions}
                </div>
              </div>
              <div className="overflow-hidden rounded-2xl border border-border/40 bg-card/60">
                <Table
                  className="table-fixed [--column-floor:6rem] max-lg:[--column-floor:9rem] any-pointer-coarse:[--column-floor:9rem] max-lg:[&_thead_th]:py-0 max-lg:[&_thead_th_div]:min-h-[44px]"
                  style={{ minWidth: `calc(${boneColumns} * var(--column-floor))` }}
                >
                  <TableHeader>
                    <TableRow>
                      {Array.from({ length: boneColumns }, (_, col) => (
                        <TableHead key={col} className="h-auto py-3">
                          <div className="flex min-h-[20px] items-center any-pointer-coarse:min-h-[44px]">
                            <Skeleton width="55%" height={10} containerClassName="flex-1" />
                          </div>
                        </TableHead>
                      ))}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {Array.from({ length: boneRows }, (_, row) => (
                      <TableRow key={row}>
                        {Array.from({ length: boneColumns }, (_, col) => (
                          <TableCell key={col} className="text-xs">
                            <Skeleton width={`${45 + (((row + 1) * (col + 3) * 7) % 40)}%`} />
                          </TableCell>
                        ))}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </SkeletonStatus>
          ) : columns.length === 0 || allRows.length === 0 ? (
            <div className="py-8">
              <EmptyState
                variant="list"
                icon={Tray}
                title={emptyTitle ?? msg("datasets.detail.rows_empty")}
              />
            </div>
          ) : (
            <FadeIn direction="none" className="flex min-h-0 flex-1 flex-col">
              <div className="mb-2 flex min-h-[44px] items-center justify-end gap-3 max-lg:[&_button]:size-[44px] lg:min-h-0">
                {toolbarLeading && (
                  <div className="me-auto min-w-0 truncate text-sm text-muted-foreground">
                    {toolbarLeading}
                  </div>
                )}
                <div className="flex items-center gap-2 shrink-0">
                  <ResetFiltersButton filters={colFilters} />
                  <ResetColumnsButton resize={colResize} />
                  <ExportTableMenu
                    iconOnly
                    disabled={filtered.length === 0}
                    getData={() => ({
                      columns,
                      rows: filtered.map((row) =>
                        Object.fromEntries(columns.map((col) => [col, row[col]])),
                      ),
                      filename: filename || "dataset",
                    })}
                  />
                  {toolbarActions}
                </div>
              </div>
              {filtered.length === 0 ? (
                <div className="rounded-soft border border-dashed border-border/60 py-8">
                  <EmptyState
                    variant="list"
                    icon={Tray}
                    title={msg("datasets.detail.rows_empty")}
                  />
                </div>
              ) : (
                <div className="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-border/40 bg-card/60">
                  {/* Per-column width floor: on narrow viewports the
                            fixed-layout table scrolls sideways (the Table
                            container is overflow-x-auto) instead of crushing
                            every column to an unreadable sliver. The two
                            44px header buttons of a touch screen need more. */}
                  <Table
                    className="table-fixed [--column-floor:6rem] max-lg:[--column-floor:9rem] any-pointer-coarse:[--column-floor:9rem] max-lg:[&_thead_th]:py-0 max-lg:[&_thead_th_div]:min-h-[44px] max-lg:[&_thead_button]:min-h-[44px] max-lg:[&_thead_button]:min-w-[44px]"
                    style={{ minWidth: `calc(${columns.length} * var(--column-floor))` }}
                  >
                    <TableHeader>
                      <TableRow>
                        {columns.map((col) => (
                          <ColumnHeader
                            key={col}
                            label={col}
                            sortKey={col}
                            currentSort={sortKey}
                            sortDir={sortDir}
                            onSort={toggleSort}
                            filterCol={col}
                            filterOptions={filterOptions[col] ?? []}
                            filters={colFilters.filters}
                            onFilter={colFilters.setColumnFilter}
                            openFilter={colFilters.openFilter}
                            setOpenFilter={colFilters.setOpenFilter}
                            width={colResize.widths[col]}
                            onResize={colResize.setColumnWidth}
                            align="start"
                          />
                        ))}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {filtered.slice(0, RENDER_ROW_CAP).map((row, i) => (
                        <TableRow
                          key={i}
                          className="cursor-pointer transition-colors duration-150 hover:bg-muted/50"
                          onClick={() => {
                            if (!window.matchMedia("(any-pointer: coarse)").matches) return;
                            cancelPendingCopy();
                            setReaderIndex(i);
                          }}
                          onDoubleClick={() => {
                            cancelPendingCopy();
                            setReaderIndex(i);
                          }}
                        >
                          {columns.map((col) => (
                            <TableCell
                              key={col}
                              className="max-w-[280px] align-top text-xs text-foreground/80"
                              style={
                                colResize.widths[col]
                                  ? {
                                      width: colResize.widths[col],
                                      maxWidth: colResize.widths[col],
                                    }
                                  : undefined
                              }
                              title={
                                isImageDataUri(row[col]) ? undefined : clipText(cellText(row[col]))
                              }
                              onClick={(e) => {
                                if (e.detail !== 1 || isImageDataUri(row[col])) return;
                                scheduleCellCopy(cellText(row[col]));
                              }}
                            >
                              {isImageDataUri(row[col]) ? (
                                <img
                                  src={row[col] as string}
                                  alt=""
                                  loading="lazy"
                                  className="size-10 rounded object-cover"
                                />
                              ) : (
                                <span
                                  dir="auto"
                                  // In a value of the other direction the "…" hangs past the text,
                                  // so the box reaches into the cell padding to show it.
                                  className="-me-2.5 line-clamp-2 break-words whitespace-normal pe-2.5 ltr:text-left rtl:text-right hover:underline underline-offset-2 decoration-foreground/40"
                                >
                                  {clipText(cellText(row[col]))}
                                </span>
                              )}
                            </TableCell>
                          ))}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
              {filtered.length > RENDER_ROW_CAP && (
                <p className="mt-2 text-center text-[0.625rem] text-muted-foreground">
                  {formatMsg("datasets.detail.rows_more", {
                    shown: formatCount(RENDER_ROW_CAP),
                    total: formatCount(filtered.length),
                  })}
                </p>
              )}
            </FadeIn>
          )}
        </div>
      )}
    </>
  );
}
