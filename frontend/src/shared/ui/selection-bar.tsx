"use client";

import * as React from "react";
import { AnimatePresence, motion } from "motion/react";
import { Trash, X } from "@/shared/ui/icons";

import { formatMsg, msg } from "@/shared/lib/messages";
import { TooltipButton } from "@/shared/ui/tooltip-button";

interface SelectionBarProps {
  count: number;
  onClear: () => void;
  onDelete: () => void;
  /** Extra ``SelectionAction`` buttons, rendered between clear and delete. */
  children?: React.ReactNode;
}

/** One round icon button in the selection bar. */
export function SelectionAction({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label} side="top">
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        className="flex size-8 cursor-pointer items-center justify-center rounded-full text-muted-foreground transition-all hover:bg-accent hover:text-foreground active:scale-95 disabled:pointer-events-none disabled:opacity-50"
        aria-label={label}
      >
        {children}
      </button>
    </TooltipButton>
  );
}

/**
 * The frame of a bottom selection bar. It centers the pill in the free space:
 * beside the sidebar from md up, and above the tab bar on a phone.
 */
export function SelectionBarFrame({ children }: { children: React.ReactNode }) {
  const frame = React.useRef<HTMLDivElement>(null);
  // globals.css puts toasts above the real height of the bar, which can wrap.
  // Only a visible bar counts: a hidden pane keeps its bar in the page.
  React.useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const root = document.documentElement;
    const reset = () => {
      element.removeAttribute("data-toast-clearance");
      root.style.removeProperty("--selection-bar-height");
    };
    const observer = new ResizeObserver(() => {
      if (element.offsetHeight === 0) return reset();
      element.setAttribute("data-toast-clearance", "selection");
      root.style.setProperty("--selection-bar-height", `${element.offsetHeight}px`);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      reset();
    };
  }, []);
  return (
    <motion.div
      ref={frame}
      initial={{ y: 24, opacity: 0, scale: 0.96 }}
      animate={{ y: 0, opacity: 1, scale: 1 }}
      exit={{ y: 24, opacity: 0, scale: 0.96 }}
      transition={{ type: "spring", stiffness: 380, damping: 30, mass: 0.8 }}
      className="fixed inset-x-0 bottom-[calc(var(--tabbar-height,0px)+12px)] z-50 mx-auto w-fit max-w-[calc(100%-1rem)] md:bottom-6 md:start-[var(--app-sidebar-width,min(291px,40vw,92vw))] md:max-w-[calc(100%-var(--app-sidebar-width,min(291px,40vw,92vw))-2rem)]"
    >
      <div className="flex flex-wrap items-center justify-center gap-1 rounded-full border border-border/60 bg-background/95 px-3 py-1.5 shadow-[var(--shadow-float)] backdrop-blur-xl">
        {children}
      </div>
    </motion.div>
  );
}

/**
 * Floating bulk-action pill for multi-select card lists (labeling sessions,
 * datasets), matching the dashboard jobs table's bottom-docked bar: count,
 * clear, any extra actions, then delete. Renders nothing until something is
 * selected.
 */
export function SelectionBar({ count, onClear, onDelete, children }: SelectionBarProps) {
  return (
    <AnimatePresence>
      {count > 0 && (
        <SelectionBarFrame>
          <span className="min-w-0 px-1 text-sm tabular-nums text-foreground">
            {formatMsg("shared.selection.count", { count })}
          </span>
          <div aria-hidden="true" className="mx-1 h-5 w-px bg-border/70" />
          <TooltipButton tooltip={msg("shared.selection.clear")} side="top">
            <button
              type="button"
              onClick={onClear}
              className="close-button [--close-btn-size:32px] [--close-btn-radius:9999px] [--close-btn-icon:16px]"
              aria-label={msg("shared.selection.clear")}
            >
              <X />
            </button>
          </TooltipButton>
          {/* Actions that only fit some selections (a single dataset's
              label/edit/share/rename) slide open and shut as one group, so
              crossing between one and two selected grows or shrinks the
              pill instead of snapping. The negative margins cancel the
              flex gap while the group is collapsed. */}
          <AnimatePresence initial={false}>
            {React.Children.toArray(children).length > 0 && (
              <motion.div
                key="extra-actions"
                initial={{ width: 0, opacity: 0, marginLeft: -2, marginRight: -2 }}
                animate={{ width: "auto", opacity: 1, marginLeft: 0, marginRight: 0 }}
                exit={{ width: 0, opacity: 0, marginLeft: -2, marginRight: -2 }}
                transition={{ type: "spring", stiffness: 380, damping: 34, mass: 0.8 }}
                className="flex shrink-0 items-center gap-1 overflow-hidden"
              >
                {children}
              </motion.div>
            )}
          </AnimatePresence>
          <TooltipButton tooltip={msg("shared.selection.delete")} side="top">
            <button
              type="button"
              onClick={onDelete}
              className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 size-8 flex items-center justify-center rounded-full text-muted-foreground transition-[background-color,color,transform] duration-150 ease-out motion-reduce:transition-none hover:bg-destructive/10 hover:text-destructive active:scale-95 cursor-pointer"
              aria-label={msg("shared.selection.delete")}
            >
              <Trash className="size-4 group-hover/btn:-rotate-12" />
            </button>
          </TooltipButton>
        </SelectionBarFrame>
      )}
    </AnimatePresence>
  );
}
