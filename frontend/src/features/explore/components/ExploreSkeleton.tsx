"use client";

import { useSyncExternalStore, type ReactNode } from "react";
import { Skeleton } from "@/shared/ui/skeleton";
import { useLayoutHint } from "@/shared/lib/layout-hint";
import {
  CorpusToggleSkeleton,
  exploreLayoutKey,
  ResultsPaneSkeleton,
  type ExploreResultsLayout,
} from "./ResultsSkeleton";

const subscribeNever = () => () => {};

/**
 * The corpus that the URL names, or null for the default one. Read from the
 * location rather than `useSearchParams`, which would suspend the route's
 * loading screen.
 */
function useUrlCorpus(): string | null {
  return useSyncExternalStore(
    subscribeNever,
    () => {
      const corpus = new URLSearchParams(window.location.search).get("corpus");
      return corpus === "mine" || corpus === "public" || corpus === "shared" ? corpus : null;
    },
    () => null,
  );
}

export function ExploreSkeleton({
  filterSummary,
}: {
  /** The URL's filters are known from the start, so their real row stands here. */
  filterSummary?: ReactNode;
}) {
  const layout = useLayoutHint<ExploreResultsLayout>(exploreLayoutKey(useUrlCorpus() ?? "last"));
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
