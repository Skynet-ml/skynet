"use client";
import * as React from "react";
import { IconSwap } from "@/shared/ui/icon-swap";
import { ArrowsIn, ArrowsOut } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { msg } from "@/shared/lib/messages";

/** The grow/shrink toggle for tables and dialogs that can fill the screen. */
export function ExpandToggleButton({
  ref,
  expanded,
  controls,
  onToggle,
  className,
}: {
  ref?: React.Ref<HTMLButtonElement>;
  expanded: boolean;
  /** Id of the element that grows. */
  controls?: string;
  onToggle: () => void;
  className?: string;
}) {
  const label = msg(
    expanded ? "shared.expandable_textarea.collapse" : "shared.expandable_textarea.expand",
  );
  return (
    <Button
      ref={ref}
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      aria-expanded={expanded}
      aria-controls={controls}
      onClick={onToggle}
      className={className}
    >
      <IconSwap id={expanded ? "collapse" : "expand"}>
        {expanded ? (
          <ArrowsIn className="size-[1.05rem] text-primary dark:text-white" aria-hidden="true" />
        ) : (
          <ArrowsOut className="size-[1.05rem] text-primary dark:text-white" aria-hidden="true" />
        )}
      </IconSwap>
    </Button>
  );
}
