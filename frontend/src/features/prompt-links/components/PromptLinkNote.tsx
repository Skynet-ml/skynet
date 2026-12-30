"use client";

import { msg } from "@/shared/lib/messages";
import { screenText } from "@/shared/lib/screen-texts";
import { LinkSimple, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** Above a draft that came from a link, until the user sends or closes it. */
export function PromptLinkNote({ onDismiss }: { onDismiss: () => void }) {
  return (
    <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
      <LinkSimple className="size-3.5 shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1">{screenText("prompt_links")("note")}</span>
      <TooltipButton tooltip={msg("shared.dismiss")}>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.dismiss")}
          onClick={onDismiss}
        >
          <X className="size-3.5" aria-hidden="true" />
        </Button>
      </TooltipButton>
    </div>
  );
}
