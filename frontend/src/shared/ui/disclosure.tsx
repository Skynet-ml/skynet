"use client";

import type { ReactNode } from "react";

import { cn } from "@/shared/lib/utils";
import { FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { HelpTip } from "@/shared/ui/help-tip";
import { CaretDown } from "@/shared/ui/icons";

/** The open and closed states of a row that grows to its content's height. */
export const cnGrid = (open: boolean) =>
  cn(
    "grid transition-[grid-template-rows,opacity] duration-200 ease-out",
    open ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0",
  );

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
      <button
        type="button"
        onClick={() => onOpenChange(!open)}
        aria-expanded={open}
        aria-controls={id}
        className={cn(
          "flex min-h-[44px] items-center gap-2 rounded-md pe-1.5 text-start text-sm font-medium lg:min-h-[24px]",
          // Inset: a dialog body can start at this edge and cut a ring outside it.
          FOCUS_RING_INSET,
        )}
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
      <div id={id} className={cnGrid(open)} inert={open ? undefined : true}>
        {/* While open, the clip starts 4px outside the content, so the focus ring of a field at the edge shows. */}
        <div className={cn("overflow-hidden", open && "-m-1 p-1")}>{children}</div>
      </div>
    </div>
  );
}
