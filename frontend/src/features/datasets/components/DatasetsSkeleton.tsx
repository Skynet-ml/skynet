"use client";

import { CaretDown, CloudArrowDown, UploadSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  LIST_TOOLBAR_BUTTON_CLASS,
  ListPageSkeleton,
  type ListRowActionSlot,
} from "@/shared/ui/list-page-skeleton";
import { AppSkeletonTheme, Ghost, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { hintedCount, useLayoutHint } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";

/** Remembers how many datasets the library last listed, for the next skeleton. */
export const DATASETS_LAYOUT_KEY = "datasets-count";

// An owned dataset's actions: share, rename | delete.
const ACTION_SLOTS: readonly ListRowActionSlot[] = ["icon", "icon", "divider", "icon"];
// The Mac app has no share dialog.
const LOCAL_ACTION_SLOTS: readonly ListRowActionSlot[] = ["icon", "divider", "icon"];

/**
 * Loading silhouette for the dataset library below the Data hub tabs: the
 * search + import + upload toolbar (the buttons are the real ones, ghosted,
 * so they take their labels' widths), then DatasetCard rows. A revisit draws
 * as many rows as the library last held, and the empty state's bones when it was empty.
 */
export function DatasetsSkeleton() {
  const count = hintedCount(useLayoutHint<number>(DATASETS_LAYOUT_KEY), 5, 12);
  if (count === 0) {
    return (
      <AppSkeletonTheme>
        <div
          className="mt-5 flex flex-col items-center gap-3 border border-transparent py-16"
          aria-hidden="true"
        >
          <Skeleton width={48} height={48} borderRadius={16} containerClassName="leading-none" />
          <div className="space-y-1 text-center">
            <p className="text-base font-medium">
              <TextBone>{msg("datasets.empty.title")}</TextBone>
            </p>
            <p className="max-w-xs text-sm">
              <TextBone>{msg("datasets.empty.body")}</TextBone>
            </p>
          </div>
          <Ghost>
            <Button variant="outline" size="sm" tabIndex={-1}>
              {msg("datasets.upload")}
            </Button>
          </Ghost>
          <Ghost>
            <Button variant="ghost" size="sm" tabIndex={-1}>
              <CloudArrowDown className="size-4" />
              {msg("connector_import.button")}
              <CaretDown className="size-3" />
            </Button>
          </Ghost>
        </div>
      </AppSkeletonTheme>
    );
  }
  return (
    <ListPageSkeleton
      count={count}
      actions={isLocalMode() ? LOCAL_ACTION_SLOTS : ACTION_SLOTS}
      toolbar={
        <>
          <Ghost>
            <Button variant="outline" tabIndex={-1} className={LIST_TOOLBAR_BUTTON_CLASS}>
              <CloudArrowDown className="size-4" />
              {msg("connector_import.button")}
              <CaretDown className="size-3" />
            </Button>
          </Ghost>
          <Ghost>
            <Button variant="outline" tabIndex={-1} className={LIST_TOOLBAR_BUTTON_CLASS}>
              <UploadSimple className="size-4" />
              {msg("datasets.upload")}
            </Button>
          </Ghost>
        </>
      }
    />
  );
}
