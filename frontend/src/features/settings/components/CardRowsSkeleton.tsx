"use client";

import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconBone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { cn } from "@/shared/lib/utils";

/**
 * The first-read placeholder of the bordered cards under a settings row: a name
 * and a detail line, then icon buttons. `mark` adds the leading logo; `stacked`
 * puts the buttons below the text on a phone, as the passkey cards do.
 */
export function CardRowsSkeleton({
  rows,
  buttons = 1,
  mark = false,
  stacked = false,
}: {
  rows: number;
  buttons?: number;
  mark?: boolean;
  stacked?: boolean;
}) {
  return (
    <SkeletonStatus>
      <div className="flex flex-col gap-2.5 ps-7">
        {Array.from({ length: rows }, (_, row) => (
          <div
            key={row}
            className={cn(
              "flex gap-3 rounded-lg border border-border/50 px-3 py-2.5",
              stacked
                ? "flex-col items-stretch sm:flex-row sm:items-center sm:justify-between"
                : "items-center justify-between",
            )}
          >
            <div className="flex min-w-0 flex-1 items-center gap-2.5">
              {mark && <IconBone />}
              <div className="flex min-w-0 flex-1 flex-col">
                <Skeleton width="35%" height={14} containerClassName="flex h-5 items-center" />
                <Skeleton width="60%" height={12} containerClassName="flex h-4 items-center" />
              </div>
            </div>
            <div className="flex shrink-0 items-center justify-end gap-1">
              {Array.from({ length: buttons }, (_, button) => (
                <IconButtonBone key={button} />
              ))}
            </div>
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}
