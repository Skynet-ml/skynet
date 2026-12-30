import * as React from "react";

import { Trash } from "@/shared/ui/icons";
import { RemovableRow } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** One device or app that has access to the account: its name, details, and a button that removes it. */
export function AccessRow({
  name,
  removeLabel,
  spinnerName,
  removing,
  disabled,
  onRemove,
  children,
}: {
  name: string;
  removeLabel: string;
  /** Names the removal for its time forecast. */
  spinnerName: string;
  removing: boolean;
  disabled: boolean;
  onRemove: () => void;
  children: React.ReactNode;
}) {
  return (
    <RemovableRow className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
      {/* The box starts at the page's start edge; the name inside keeps its own direction. */}
      <div className="flex min-w-0 flex-col items-start">
        <p
          dir="auto"
          title={name}
          className="max-w-full truncate text-sm font-medium text-foreground"
        >
          {name}
        </p>
        {children}
      </div>
      <TooltipButton tooltip={removeLabel}>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={removeLabel}
          disabled={disabled}
          onClick={onRemove}
          className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
        >
          {removing ? (
            <Spinner name={spinnerName} idle={<Trash className="size-4" />} />
          ) : (
            <Trash className="size-4" />
          )}
        </Button>
      </TooltipButton>
    </RemovableRow>
  );
}
