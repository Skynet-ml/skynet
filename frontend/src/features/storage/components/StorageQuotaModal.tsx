"use client";

import * as React from "react";
import Link from "next/link";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { formatMsg, msg } from "@/shared/lib/messages";
import { formatStorageSize } from "@/shared/lib/formatters";
import type { StorageUsageResponse } from "@/shared/lib/api";
import { cn } from "@/shared/lib/utils";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { categoryLabel, categoryMeta } from "../lib/categories";
import { StackedUsageBar } from "./StackedUsageBar";

/** Inputs for the presentational quota modal; data is fetched by the host. */
interface StorageQuotaModalProps {
  open: boolean;
  usage: StorageUsageResponse | null;
  loading: boolean;
  onClose: () => void;
}

/**
 * The account-wide storage budget modal: a usage meter, a per-category
 * breakdown of where the space went, and links to the two places a user frees
 * it. Presentational — the host owns the open state and the usage fetch.
 */
export function StorageQuotaModal({ open, usage, loading, onClose }: StorageQuotaModalProps) {
  const { setMode, switchable } = useResourceMode();
  const usedBytes = usage?.used_bytes ?? 0;
  const quotaBytes = usage?.quota_bytes ?? 0;

  const rows = React.useMemo(() => {
    if (!usage) return [];
    return Object.entries(usage.breakdown)
      .filter(([, bytes]) => bytes > 0)
      .map(([key, bytes]) => ({ key, bytes }))
      .sort((a, b) => b.bytes - a.bytes);
  }, [usage]);
  const boneRows = useSkeletonRows("storage-breakdown", 28, 4);
  const wait = useWait({
    key: "storage-quota",
    active: open && loading,
    // The first figures have no breakdown, and a failed read adds none.
    failed: !open || rows.length === 0,
  });
  useRememberedCount("storage-breakdown", rows.length > 0 ? rows.length : null);

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <DialogTitleRow
          title={msg("storage.quota.title")}
          description={msg("storage.quota.body")}
        />

        <div>
          <StackedUsageBar rows={rows} quota={quotaBytes} />
          <p className="mt-1.5 text-end text-xs text-muted-foreground tabular-nums">
            {usage ? (
              formatMsg("storage.quota.usage", {
                used: formatStorageSize(usedBytes),
                total: formatStorageSize(quotaBytes),
              })
            ) : (
              <Skeleton width={96} />
            )}
          </p>
        </div>

        {(loading || rows.length > 0) && (
          <div className="relative">
            <h3 className="mb-2 text-sm! font-medium! text-foreground">
              {msg("storage.quota.breakdown_title")}
            </h3>
            {loading ? (
              <SkeletonStatus label={msg("storage.quota.loading")}>
                <div className="flex flex-col gap-2">
                  {Array.from({ length: boneRows }, (_, row) => (
                    <div key={row} className="flex items-center gap-2 text-sm">
                      <span className="size-2 shrink-0 rounded-full bg-border" />
                      <Skeleton width="45%" containerClassName="min-w-0 flex-1" />
                      <Skeleton width={48} containerClassName="shrink-0" />
                    </div>
                  ))}
                </div>
              </SkeletonStatus>
            ) : (
              <ul className="flex flex-col gap-2">
                {rows.map(({ key, bytes }) => (
                  <li key={key} className="flex items-center gap-2 text-sm">
                    <span
                      className={cn(
                        "size-2 shrink-0 rounded-full",
                        categoryMeta(key)?.swatch ?? "bg-border",
                      )}
                      aria-hidden="true"
                    />
                    <span className="min-w-0 flex-1 truncate text-foreground">
                      {categoryLabel(key)}
                    </span>
                    <span className="text-muted-foreground tabular-nums">
                      {formatStorageSize(bytes)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <WaitProgress wait={wait} label={msg("storage.quota.loading")} floating />
          </div>
        )}

        <Button
          asChild
          onClick={() => {
            // In the Mac app only the web account sends this 409, and /storage
            // opens there only under the Web pick (SKY-1187).
            if (switchable) setMode("hosted");
            onClose();
          }}
          className="w-full"
        >
          <Link href="/storage">{msg("storage.quota.cta.manage")}</Link>
        </Button>
      </DialogContent>
    </Dialog>
  );
}
