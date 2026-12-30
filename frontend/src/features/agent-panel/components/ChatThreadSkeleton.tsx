"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Bone, Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

// As CHAT_COLUMN in agent-thread.tsx. An import would pull the thread's code into the first load.
const COLUMN =
  "mx-auto w-full max-w-[calc(var(--chat-width,48rem)+1.5rem)] px-3 md:max-w-[calc(var(--chat-width,48rem)+2.5rem)] md:px-5";

const TURNS = [
  { asked: "45%", lines: ["96%", "88%", "62%"] },
  { asked: "60%", lines: ["92%", "97%", "80%", "40%"] },
  { asked: "38%", lines: ["90%", "70%"] },
];

/**
 * A saved chat while its messages load: the user's bubbles at the end side, the replies as lines.
 * It shows at once: a chat that loads is never blank, and a ring shows only for a slow load.
 */
export function ChatThreadSkeleton({ wait = null }: { wait?: Wait | null }) {
  return (
    <div
      data-thread-loading=""
      role="status"
      className="relative mb-0 h-full space-y-5 overflow-hidden"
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

/** The whole chat before its code is there: the thread's column, and the composer's place below it. */
export function ChatPaneSkeleton({ wait = null }: { wait?: Wait | null }) {
  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <div className={cn(COLUMN, "min-h-0 flex-1 py-4")}>
        <ChatThreadSkeleton wait={wait} />
      </div>
      <div className={cn(COLUMN, "shrink-0 pb-3")}>
        <Bone className="h-24 w-full rounded-2xl" />
      </div>
    </div>
  );
}
