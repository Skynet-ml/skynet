"use client";

import * as React from "react";

import type { ComputerKind } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { X } from "@/shared/ui/icons";
import { RemovableRow } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_ICON_CLASS } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { KIND_ICONS } from "../kinds";

export function ComputerRow({
  name,
  kind = "desktop",
  detail,
  onRemove,
  children,
}: {
  name: string;
  kind?: ComputerKind;
  detail: React.ReactNode;
  onRemove?: () => void;
  children?: React.ReactNode;
}) {
  const removeLabel = msg("phone_access.remove_aria", { name });
  const Picture = KIND_ICONS[kind];
  return (
    <RemovableRow>
      <div className="flex items-center gap-3 py-2">
        <Picture className={SETTINGS_ICON_CLASS} aria-hidden="true" />
        <div className="flex min-w-0 flex-1 flex-col items-start">
          <p dir="auto" title={name} className="max-w-full truncate text-sm text-foreground">
            {name}
          </p>
          <p className="text-xs text-muted-foreground">{detail}</p>
        </div>
        {children}
        {onRemove && (
          <TooltipButton tooltip={removeLabel}>
            <Button size="icon-sm" variant="ghost" aria-label={removeLabel} onClick={onRemove}>
              <X className="size-3.5" aria-hidden="true" />
            </Button>
          </TooltipButton>
        )}
      </div>
    </RemovableRow>
  );
}
