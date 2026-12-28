"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

const TURNS = [
  { asked: "45%", lines: ["96%", "88%", "62%"] },
  { asked: "60%", lines: ["92%", "97%", "80%", "40%"] },
  { asked: "38%", lines: ["90%", "70%"] },
];

/**
 * A saved chat while its messages load: the user's bubbles at the end side, the replies as lines.
 * It shows only after a short wait, so a chat that loads fast does not flash it.
 */
export function ChatThreadSkeleton({ wait = null }: { wait?: Wait | null }) {
  return (
    <div
      data-thread-loading=""
      role="status"
      className="relative mb-0 h-full space-y-5 overflow-hidden animate-in fade-in delay-300 fill-mode-backwards motion-reduce:animation-duration-[1ms]"
    >
      <span className="sr-only">{msg("shared.agent.ui_loading")}</span>
      <WaitProgress wait={wait} label={msg("shared.agent.ui_loading")} floating />
      {TURNS.map(({ asked, lines }) => (
        <div key={asked} aria-hidden="true" className="space-y-3">
          <div className="flex justify-end">
            <div style={{ width: asked }}>
              <Skeleton height={38} borderRadius={12} containerClassName="block leading-none" />
            </div>
          </div>
          <div>
            {lines.map((width) => (
              <Skeleton key={width} width={width} height={13} className="mb-2.5" />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
