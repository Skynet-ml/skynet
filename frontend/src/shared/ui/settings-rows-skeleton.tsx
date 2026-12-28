"use client";

import { msg } from "@/shared/lib/messages";
import { settingsRowClass } from "@/shared/ui/settings-row";
import { Bone, Skeleton } from "@/shared/ui/skeleton";

/**
 * The first-read placeholder of a settings tab: rows in the exact frame of
 * `SettingsRow` with an icon button, so the content takes their place with no
 * layout jump. `inline` is the prop of the rows that it stands for.
 */
export function SettingsRowsSkeleton({ rows, inline = false }: { rows: number; inline?: boolean }) {
  return (
    <div role="status">
      <span className="sr-only">{msg("share.loading")}</span>
      <div aria-hidden="true">
        {Array.from({ length: rows }, (_, row) => (
          <div
            key={row}
            className={settingsRowClass({ inline, described: true })}
          >
            <div className="flex min-w-0 flex-1 items-start gap-3">
              <Skeleton
                width={16}
                height={16}
                borderRadius={4}
                containerClassName="mt-0.5 shrink-0"
              />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <Skeleton width="35%" height={14} />
                <Skeleton width="60%" height={12} />
              </div>
            </div>
            <div className={inline ? undefined : "ps-7 sm:ps-0"}>
              <Bone className="size-8 any-pointer-coarse:size-[44px]" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
