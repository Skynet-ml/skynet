"use client";

import type { ReactNode } from "react";

import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { WaitProgress } from "@/shared/ui/wait-progress";

/** A skeleton; a long first read shows the loader with its progress in place of it. */
export function LoadingArea({ wait, children }: { wait: Wait | null; children: ReactNode }) {
  return (
    <div className="relative">
      {children}
      <WaitProgress wait={wait} label={msg("share.loading")} floating />
    </div>
  );
}
