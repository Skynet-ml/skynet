"use client";

import type { ReactNode } from "react";
import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";

/** A page that loads: its bones, or for a slow load the ring with the progress and the time. */
export function PageLoading({ wait, skeleton }: { wait: Wait | null; skeleton?: ReactNode }) {
  return (
    <div className="relative">
      <LoadingState wait={wait} fullPage skeleton={skeleton} className="min-h-dvh" />
      {wait && (
        <div className="absolute inset-x-0 top-1/2 mt-12 flex justify-center px-4">
          <WaitProgress wait={wait} label={msg("share.loading")} />
        </div>
      )}
    </div>
  );
}
