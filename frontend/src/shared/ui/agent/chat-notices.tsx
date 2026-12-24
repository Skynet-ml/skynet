"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowUUpLeft, Cpu } from "@/shared/ui/icons";

// Drawn like the "Context compacted" marker: centered between two hairlines.
const LINE = "flex w-full min-w-0 items-center gap-3 py-1 text-[0.8125rem] leading-5 text-muted-foreground";

/** The line before a turn that runs on another model than the turn before it. */
export function ModelChangedNotice({ fromModel, toModel }: { fromModel: string; toModel: string }) {
  return (
    <div className={LINE}>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
      <span className="flex min-w-0 shrink items-center gap-2">
        <Cpu className="size-3.5 shrink-0" aria-hidden />
        <span dir="auto" className="min-w-0 truncate">
          {/* Isolates keep a name that ends in punctuation whole inside an RTL sentence. */}
          {formatMsg("shared.agent.model_changed", {
            from: `⁨${fromModel}⁩`,
            to: `⁨${toModel}⁩`,
          })}
        </span>
      </span>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
    </div>
  );
}

/** The end of a rewound chat: the turns after it are hidden until the send replaces them. */
export function RewindMarker({ onUndo }: { onUndo: () => void }) {
  return (
    <div role="status" className={LINE}>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
      <span className="flex min-w-0 shrink flex-wrap items-center justify-center gap-x-2">
        <ArrowUUpLeft className="size-3.5 shrink-0 rtl:-scale-x-100" aria-hidden />
        <span className="min-w-0">{msg("shared.agent.rewound")}</span>
        <button
          type="button"
          onClick={onUndo}
          className="shrink-0 cursor-pointer font-medium text-foreground hover:underline focus-visible:underline focus-visible:outline-none"
        >
          {msg("shared.agent.rewind_undo")}
        </button>
      </span>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
    </div>
  );
}
