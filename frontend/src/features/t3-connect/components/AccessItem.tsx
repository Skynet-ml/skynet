import type * as React from "react";

import { Button } from "@/shared/ui/primitives/button";
import type { Desktop } from "@/shared/ui/icons";
import { X } from "@/shared/ui/icons";
import { SETTINGS_ICON_CLASS } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** One device or guest that can reach this computer, with the button that ends it. */
export function AccessItem({
  icon: Icon,
  name,
  detail,
  removeLabel,
  onRemove,
  children,
}: {
  icon: typeof Desktop;
  name: string;
  detail: string;
  removeLabel: string;
  onRemove: () => void;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex items-center gap-3 py-2">
      <Icon className={SETTINGS_ICON_CLASS} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p dir="auto" className="truncate text-sm text-foreground">
          {name}
        </p>
        <p className="text-xs text-muted-foreground">{detail}</p>
      </div>
      {children}
      <TooltipButton tooltip={removeLabel}>
        <Button size="icon-sm" variant="ghost" aria-label={removeLabel} onClick={onRemove}>
          <X className="size-3.5" aria-hidden="true" />
        </Button>
      </TooltipButton>
    </div>
  );
}
