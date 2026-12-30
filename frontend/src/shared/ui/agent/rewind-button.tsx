"use client";

import { PencilSimple } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { Button } from "@/shared/ui/primitives/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/shared/ui/primitives/tooltip";

/** The "Edit from here" icon button in a user message's action row. */
export function RewindButton({
  onRewind,
  disabled = false,
}: {
  onRewind: () => void;
  disabled?: boolean;
}) {
  // Its own provider: the user bubble renders it outside the actions row.
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          {/* Not the native `disabled`, which would also stop the tooltip and drop the focus. */}
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={disabled ? undefined : onRewind}
            aria-disabled={disabled || undefined}
            aria-label={msg("shared.agent.edit_from_here")}
            className="aria-disabled:cursor-default aria-disabled:opacity-50"
          >
            <PencilSimple className="size-3.5" />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="top" dir={getActiveDir()}>
          {msg("shared.agent.edit_from_here")}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
