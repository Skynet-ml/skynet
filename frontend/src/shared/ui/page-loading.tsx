"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";

/** The full-page spinner, with the progress and the time of a long wait below it. */
export function PageLoading({ wait }: { wait: Wait | null }) {
  return (
    <div className="relative">
      <LoadingState fullPage className="min-h-dvh" />
      <div className="absolute inset-x-0 top-1/2 mt-12 flex justify-center px-4">
        <WaitProgress wait={wait} label={msg("share.loading")} />
      </div>
    </div>
  );
}
