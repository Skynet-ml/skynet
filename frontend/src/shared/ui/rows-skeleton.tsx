"use client";

import type { ReactNode } from "react";
import { cn } from "@/shared/lib/utils";
import { msg } from "@/shared/lib/messages";
import { Skeleton } from "@/shared/ui/skeleton";

/**
 * The loading state of content whose shape we know: bones in the real layout,
 * hidden from screen readers, plus the one line they hear instead. For content
 * whose shape we do not know, use `LoadingState` (the spinner).
 */
export function SkeletonStatus({
  label,
  className,
  children,
}: {
  label?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div role="status" className={className}>
      <span className="sr-only">{label ?? msg("share.loading")}</span>
      <div aria-hidden="true">{children}</div>
    </div>
  );
}

/** The bone of one chart while its code or data loads; a number is px, "100%" fills the parent. */
export function ChartSkeleton({ height }: { height: number | string }) {
  return (
    <div aria-hidden="true" style={{ height }}>
      <Skeleton height="100%" borderRadius={10} containerClassName="block h-full leading-none" />
    </div>
  );
}

const WIDTHS = ["58%", "42%", "66%", "50%"];

/**
 * Bones of a plain list. Pass the real list's and row's classes, so the frame
 * and spacing are the real ones. `icon` and `end` are the sizes of the leading
 * mark and the trailing control in px; the mark follows the root font size, as a
 * `size-*` icon does. `meta` adds the small second line.
 */
export function RowsSkeleton({
  rows,
  label,
  className,
  rowClassName,
  icon,
  meta = false,
  end,
}: {
  rows: number;
  label?: string;
  className?: string;
  rowClassName?: string;
  icon?: number;
  meta?: boolean;
  end?: number;
}) {
  return (
    <SkeletonStatus label={label}>
      <div className={className}>
        {Array.from({ length: rows }, (_, row) => (
          <div key={row} className={cn("flex items-center gap-3", rowClassName)}>
            {icon !== undefined && (
              <Skeleton
                width={`${icon / 16}rem`}
                height={`${icon / 16}rem`}
                borderRadius={Math.min(10, icon / 4)}
                containerClassName="shrink-0 leading-none"
              />
            )}
            <div className="min-w-0 flex-1">
              <div className="text-sm">
                <Skeleton width={WIDTHS[row % WIDTHS.length]} />
              </div>
              {meta && (
                <div className="mt-1 text-xs">
                  <Skeleton width="34%" />
                </div>
              )}
            </div>
            {end !== undefined && (
              <Skeleton width={end} height={16} containerClassName="shrink-0 leading-none" />
            )}
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}
