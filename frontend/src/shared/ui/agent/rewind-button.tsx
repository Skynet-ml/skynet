"use client";

import { ArrowUUpLeft } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { Button } from "@/shared/ui/primitives/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/shared/ui/primitives/tooltip";

/** The "Rewind to here" icon button in a message's action row. */
export function RewindButton({ onRewind }: { onRewind: () => void }) {
  // Its own provider: the user bubble renders it outside the actions row.
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={onRewind}
            aria-label={msg("shared.agent.rewind")}
          >
            <ArrowUUpLeft className="size-3.5 rtl:-scale-x-100" />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="top" dir={getActiveDir()}>
          {msg("shared.agent.rewind")}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
