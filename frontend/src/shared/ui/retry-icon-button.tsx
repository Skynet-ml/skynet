"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import { ArrowCounterClockwise, type Icon } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

interface RetryIconButtonProps
  extends Omit<React.ComponentProps<typeof Button>, "aria-label" | "children" | "size"> {
  label: string;
  loading?: boolean;
  /** Names the retried work for its time forecast. */
  loadingName?: string;
  icon?: Icon;
  tooltipSide?: "top" | "right" | "bottom" | "left";
}

/** Render the app-standard retry action as an end-aligned icon with a tooltip. */
export function RetryIconButton({
  label,
  loading = false,
  loadingName = "retry",
  icon: RetryIcon = ArrowCounterClockwise,
  tooltipSide = "top",
  className,
  disabled,
  variant = "ghost",
  ...props
}: RetryIconButtonProps) {
  return (
    <TooltipButton tooltip={label} side={tooltipSide}>
      <Button
        {...props}
        variant={variant}
        size="icon-sm"
        className={cn("ms-auto text-muted-foreground hover:text-foreground", className)}
        disabled={disabled || loading}
        aria-label={label}
        aria-busy={loading || undefined}
      >
        <IconSwap id={loading ? "loading" : "retry"}>
          {loading ? (
            <Spinner
              className="size-3.5"
              name={loadingName}
              idle={<RetryIcon className="size-3.5" aria-hidden="true" />}
            />
          ) : (
            <RetryIcon className="size-3.5" aria-hidden="true" />
          )}
        </IconSwap>
      </Button>
    </TooltipButton>
  );
}
