"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowSquareOut, ChartLineUp } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { StatusBadge } from "@/shared/ui/status-badge";
import type { DatasetOptimizationRef } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { formatRelativeTime } from "@/shared/lib/formatters";

/**
 * Toolbar button on the dataset page listing every optimization the caller can
 * see that was submitted from this dataset — the reverse of an optimization's
 * source-dataset link. ``null`` optimizations means still loading.
 */
export function DatasetUsageButton({
  optimizations,
}: {
  optimizations: DatasetOptimizationRef[] | null;
}) {
  const count = optimizations?.length ?? 0;
  const boneRows = useSkeletonRows("dataset-usage", 40, 3);
  useRememberedCount("dataset-usage", count > 0 ? count : null);
  const [open, setOpen] = useState(false);
  // The user sees the wait only while the list is open. The read begins before that, so its time
  // here teaches nothing.
  const wait = useWait({
    key: "dataset-usage",
    active: open && optimizations === null,
    failed: true,
    typicalMs: 2000,
  });
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="sm" className="gap-1.5 text-muted-foreground">
          <ChartLineUp className="size-4" aria-hidden="true" />
          {msg("datasets.detail.tab.usage")}
          {count > 0 && <CountPill>{count}</CountPill>}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-1.5">
        {optimizations === null ? (
          <div className="relative">
            <RowsSkeleton
              rows={boneRows}
              label={msg("datasets.detail.loading")}
              className="max-h-80 overflow-hidden"
              rowClassName="min-h-[40px] gap-2.5 px-2.5 py-2 any-pointer-coarse:min-h-[44px]"
              end={72}
            />
            <WaitProgress floating wait={wait} label={msg("datasets.detail.loading")} />
          </div>
        ) : optimizations.length === 0 ? (
          <EmptyState
            variant="list"
            icon={ChartLineUp}
            title={msg("datasets.detail.used_by_empty")}
          />
        ) : (
          <ul className="max-h-80 overflow-y-auto edge-fade-y">
            {optimizations.map((opt) => (
              <li key={opt.optimization_id}>
                <Link
                  href={`/optimizations/${opt.optimization_id}`}
                  className="group/link flex min-h-[40px] items-center gap-2.5 rounded-md px-2.5 py-2 transition-colors hover:bg-accent/40"
                >
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
                    {opt.name || opt.optimization_id}
                  </span>
                  {opt.status && <StatusBadge status={opt.status} />}
                  {opt.created_at && (
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {formatRelativeTime(opt.created_at)}
                    </span>
                  )}
                  <ArrowSquareOut className="size-4 shrink-0 text-muted-foreground/60 transition-colors group-hover/link:text-foreground" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}
