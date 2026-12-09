"use client";

import { GitFork } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { Button } from "@/shared/ui/primitives/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/shared/ui/primitives/tooltip";

/** The "Fork from here" icon button in a message's action row. */
export function ForkButton({ onFork }: { onFork: () => void }) {
  // Its own provider: the user bubble renders it outside the actions row.
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={onFork}
            aria-label={msg("shared.agent.fork")}
          >
            <GitFork className="size-3.5" />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="top" dir={getActiveDir()}>
          {msg("shared.agent.fork")}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
