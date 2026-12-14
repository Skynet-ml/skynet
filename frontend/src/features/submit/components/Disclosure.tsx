"use client";

import type { ReactNode } from "react";

import { HelpTip } from "@/shared/ui/help-tip";
import { CaretDown } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";

import { cnGrid } from "./blackbox/shared";

// Optional controls fold behind a caret: closed, the panel is out of the tab
// order as well as out of sight.
export function Disclosure({
  id,
  label,
  tip,
  open,
  onOpenChange,
  children,
}: {
  id: string;
  label: ReactNode;
  tip?: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => onOpenChange(!open)}
          aria-expanded={open}
          aria-controls={id}
          className="flex min-h-[44px] items-center gap-2 text-start text-sm font-medium lg:min-h-0"
        >
          <CaretDown
            className={cn("size-4 transition-transform", open && "rotate-180")}
            aria-hidden="true"
          />
          {tip ? (
            <HelpTip text={tip}>
              <span>{label}</span>
            </HelpTip>
          ) : (
            <span>{label}</span>
          )}
        </button>
      </div>
      <div id={id} className={cnGrid(open)} inert={open ? undefined : true}>
        <div className="overflow-hidden">{children}</div>
      </div>
    </div>
  );
}
