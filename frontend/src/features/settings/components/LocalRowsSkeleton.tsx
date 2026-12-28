"use client";

import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { cn } from "@/shared/lib/utils";
import { Bone, IconButtonBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

/**
 * The search field and the rows of this Mac's plugins or skills, while the first read runs.
 * With no rows the last time, the line `empty` that the list showed then.
 */
export function LocalRowsSkeleton({ rows, empty }: { rows: number; empty: string }) {
  return (
    <SkeletonStatus>
      {rows === 0 ? (
        <p className="py-4 text-center text-sm">
          <TextBone>{empty}</TextBone>
        </p>
      ) : (
        <div className="flex flex-col gap-2.5">
          <Bone className={cn(TOUCH_FIELD_SM, "w-full rounded-lg")} />
          <ul className="flex flex-col gap-2">
            {Array.from({ length: rows }, (_, row) => (
              <li
                key={row}
                className="flex items-center gap-1 rounded-lg border border-border/50 pe-2"
              >
                <div className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2.5">
                  <Bone className="size-7" />
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <Skeleton width="30%" height={14} containerClassName="flex h-5 items-center" />
                    <Skeleton width="70%" height={12} containerClassName="flex h-4 items-center" />
                  </div>
                </div>
                <Bone className="mx-1 h-5 w-9 rounded-full" />
                <IconButtonBone />
              </li>
            ))}
          </ul>
        </div>
      )}
    </SkeletonStatus>
  );
}
