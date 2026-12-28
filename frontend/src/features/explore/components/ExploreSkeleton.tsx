"use client";

import type { ReactNode } from "react";
import { Skeleton } from "@/shared/ui/skeleton";
import { useLayoutHint } from "@/shared/lib/layout-hint";
import {
  CorpusToggleSkeleton,
  exploreLayoutKey,
  ResultsPaneSkeleton,
  type ExploreResultsLayout,
} from "./ResultsSkeleton";

export function ExploreSkeleton({
  filterSummary,
}: {
  /** The URL's filters are known from the start, so their real row stands here. */
  filterSummary?: ReactNode;
}) {
  const layout = useLayoutHint<ExploreResultsLayout>(exploreLayoutKey("last"));
  return (
    <div className="pb-16">
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-col gap-3">
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-2.5" aria-hidden="true">
            <div className="flex items-center justify-center">
              <CorpusToggleSkeleton />
            </div>
            <Skeleton
              height="100%"
              borderRadius={10}
              containerClassName="block h-11 leading-none"
            />
          </div>
          {filterSummary}
        </div>
        <ResultsPaneSkeleton layout={layout} />
      </div>
    </div>
  );
}
