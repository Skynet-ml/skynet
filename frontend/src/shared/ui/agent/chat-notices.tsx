"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Cpu, GitFork } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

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

/** The line between the turns that a fork took from its source and its own turns. */
export function ForkedNotice({ onOpenSource }: { onOpenSource?: () => void }) {
  return (
    <div className={LINE}>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
      <span className="flex min-w-0 shrink flex-wrap items-center justify-center gap-x-2">
        <GitFork className="size-3.5 shrink-0" aria-hidden />
        <span className="min-w-0">{msg("shared.agent.forked")}</span>
        {onOpenSource && (
          <Button type="button" variant="link" size="xs" className="px-0" onClick={onOpenSource}>
            {msg("shared.agent.fork_source")}
          </Button>
        )}
      </span>
      <span aria-hidden className="h-px min-w-4 flex-1 bg-border" />
    </div>
  );
}
