"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import { TooltipButton } from "@/shared/ui/tooltip-button";

const CANVAS_FOCUS_RING =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary/45";

/** The bordered strip that holds a canvas's zoom and view controls. */
export function CanvasControlGroup({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className={cn(
        "flex items-center overflow-hidden rounded-lg border border-border/60 bg-background/95 backdrop-blur",
        className,
      )}
      {...props}
    />
  );
}

/** Thin separator between control clusters inside a ``CanvasControlGroup``. */
export function CanvasControlDivider() {
  return <span aria-hidden="true" className="h-4 w-px shrink-0 bg-border/70" />;
}

/** Square icon control for canvas zoom, reset and fullscreen actions. */
export function CanvasControlButton({
  icon: Icon,
  label,
  onClick,
  pressed,
  disabled,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  onClick: () => void;
  pressed?: boolean;
  disabled?: boolean;
}) {
  // An icon has no name in a production build, so its changes are counted.
  const [seen, setSeen] = React.useState({ Icon, changes: 0 });
  if (seen.Icon !== Icon) setSeen({ Icon, changes: seen.changes + 1 });
  return (
    <TooltipButton tooltip={label}>
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        aria-label={label}
        aria-pressed={pressed}
        className={cn(
          "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 inline-flex size-8 cursor-pointer items-center justify-center transition-colors duration-150 ease-out motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50",
          CANVAS_FOCUS_RING,
          pressed
            ? "bg-foreground text-background hover:bg-foreground/90"
            : "text-muted-foreground hover:bg-accent hover:text-foreground",
        )}
      >
        <IconSwap id={String(seen.changes)}>
          <Icon className="size-4" />
        </IconSwap>
      </button>
    </TooltipButton>
  );
}
