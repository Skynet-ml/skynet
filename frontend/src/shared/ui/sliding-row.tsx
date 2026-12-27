"use client";

import type { ComponentProps } from "react";

import { useIndicator } from "@/shared/hooks/use-indicator";
import { cn } from "@/shared/lib/utils";
import { HIGHLIGHT_EASE_CLASS } from "@/shared/ui/motion";

/**
 * A row of tabs or segments of any width, with one highlight that slides to
 * the child marked `data-active="true"`. The highlight lies behind the
 * children, so the active child must have no background of its own. When the
 * idle children have one, pass `z-0` in `pillClassName` and lift the labels.
 */
export function SlidingRow({
  activeKey,
  pillClassName,
  className,
  children,
  ...props
}: Omit<ComponentProps<"div">, "ref"> & { activeKey: unknown; pillClassName: string }) {
  const { ref, box, moved } = useIndicator<HTMLDivElement>(activeKey);
  return (
    <div ref={ref} className={cn("relative isolate", className)} {...props}>
      {children}
      {box && (
        <span
          aria-hidden="true"
          data-sliding-highlight=""
          className={cn(
            "pointer-events-none absolute left-0 top-0 -z-10",
            moved && cn("transition-[transform,width]", HIGHLIGHT_EASE_CLASS),
            pillClassName,
          )}
          style={{
            width: box.width,
            height: box.height,
            transform: `translate(${box.x}px, ${box.y}px)`,
          }}
        />
      )}
    </div>
  );
}
