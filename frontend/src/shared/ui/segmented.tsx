"use client";

import type { CSSProperties, ReactNode } from "react";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { cn } from "@/shared/lib/utils";
import { useIndicator } from "@/shared/hooks/use-indicator";
import { HIGHLIGHT_EASE_CLASS } from "@/shared/ui/motion";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { radioNavigationIndex } from "@/shared/lib/radio-navigation";

export interface SegmentedOption<T extends string> {
  value: T;
  /** Visible text; for an icon-only control it becomes the accessible name. */
  label: string;
  /** A ``size-3.5`` icon rendered before the label. */
  icon?: ReactNode;
  /** After the label, e.g. a count pill. */
  trailing?: ReactNode;
  desc?: string;
  // Shown while the option is hovered or focused; explains it without taking
  // a line in the card.
  tip?: ReactNode;
  /** Accessible name when it should say more than the visible label. */
  ariaLabel?: string;
  /** Native tooltip, e.g. why a disabled option is unavailable. */
  title?: string;
  disabled?: boolean;
}

/**
 * Single-choice segmented control with a sliding pill: a ``radiogroup`` with
 * roving focus and arrow-key navigation. ``size="sm"`` sits inside toolbars
 * and label rows; the default spans its field.
 */
export function Segmented<T extends string>({
  value,
  onChange,
  options,
  label,
  size = "default",
  iconOnly = false,
  fitLabels = false,
  square = false,
  className,
  segmentClassName,
  controls,
}: {
  /** ``null`` when the current state matches none of the options. */
  value: T | null;
  onChange: (v: T) => void;
  options: ReadonlyArray<SegmentedOption<T>>;
  /** Accessible name of the group; omit when a visible label names it already. */
  label?: string;
  size?: "default" | "sm";
  /** Show only the icons; each option's label names it for screen readers. */
  iconOnly?: boolean;
  /**
   * Below ``sm``, give each column the width of its label, so one long label
   * takes the free space of the short ones. Wider screens keep equal columns.
   */
  fitLabels?: boolean;
  /** Square corners, for a control that sits in the square header. */
  square?: boolean;
  /** Layout for the track (width, alignment). */
  className?: string;
  /** Layout for every segment (e.g. a fixed width). */
  segmentClassName?: string;
  /** Id of the region the choice swaps, set as every segment's ``aria-controls``. */
  controls?: string;
}) {
  const sm = size === "sm";
  const selectedIndex = options.findIndex((o) => o.value === value);
  const focusIndex = Math.max(0, selectedIndex);
  // Columns are equal, so the pill's box follows from the index alone. It
  // slides on inset-inline-start in the track's own coordinates: a framer
  // layoutId pill projects in page space and drifts vertically whenever the
  // content around the control reflows on the same click.
  const inset = sm ? 2 : 4;
  const count = options.length;
  const segment = `((100% - ${2 * inset + inset * (count - 1)}px) / ${count})`;
  // Columns that fit their labels are not equal, so there the pill is measured.
  const { ref, box, moved } = useIndicator<HTMLDivElement>(value);

  const moveTo = (from: number, key: string, target: HTMLElement) => {
    const rtl = getActiveDir() === "rtl";
    let next = radioNavigationIndex(key, from, options.length, rtl);
    if (next === null) return false;
    // Disabled options are skipped: Home/End walk inward, arrows keep going.
    const walk = key === "Home" ? "ArrowDown" : key === "End" ? "ArrowUp" : key;
    for (let i = 0; i < options.length && options[next]?.disabled; i++) {
      next = radioNavigationIndex(walk, next, options.length, rtl) ?? next;
    }
    const option = options[next];
    if (!option || option.disabled) return false;
    onChange(option.value);
    target.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus();
    return true;
  };

  return (
    <div
      ref={fitLabels ? ref : undefined}
      className={cn(
        "relative grid bg-muted",
        fitLabels
          ? "grid-cols-[repeat(var(--segments),auto)] sm:grid-cols-[repeat(var(--segments),minmax(0,1fr))]"
          : "grid-cols-[repeat(var(--segments),minmax(0,1fr))]",
        sm
          ? "inline-grid w-auto gap-0.5 rounded-[calc(var(--radius-soft)+0.125rem)] p-0.5"
          : "w-full gap-1 rounded-[calc(var(--radius-soft)+0.25rem)] p-1",
        square && "rounded-none",
        className,
      )}
      style={{ "--segments": count } as CSSProperties}
      role="radiogroup"
      aria-label={label}
    >
      {selectedIndex >= 0 && (!fitLabels || box) && (
        <span
          aria-hidden="true"
          className={cn(
            "pointer-events-none absolute bg-primary-fill",
            square ? "rounded-none" : "rounded-soft",
            (!fitLabels || moved) &&
              cn("transition-[inset-inline-start,left,width]", HIGHLIGHT_EASE_CLASS),
          )}
          style={{
            top: inset,
            bottom: inset,
            ...(fitLabels && box
              ? { left: box.x, width: box.width }
              : {
                  width: `calc(${segment})`,
                  insetInlineStart: `calc(${inset}px + ${selectedIndex} * (${segment} + ${inset}px))`,
                }),
          }}
        />
      )}
      {options.map((o, index) => {
        const selected = o.value === value;
        const button = (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={selected}
            data-active={selected}
            aria-label={o.ariaLabel ?? (iconOnly ? o.label : undefined)}
            aria-controls={controls}
            title={o.title ?? (iconOnly && !o.tip ? o.label : undefined)}
            disabled={o.disabled}
            tabIndex={index === focusIndex ? 0 : -1}
            onKeyDown={(event) => {
              if (moveTo(index, event.key, event.currentTarget)) event.preventDefault();
            }}
            onClick={() => onChange(o.value)}
            className={cn(
              "relative min-w-0 cursor-pointer text-center font-medium press duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-40",
              square ? "rounded-none" : "rounded-soft",
              sm ? "min-h-[44px] px-2.5 py-1 text-xs" : "min-h-[44px] px-2 py-2 text-sm sm:px-3",
              "lg:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
              selected
                ? "text-primary-foreground"
                : "text-foreground/70 hover:text-foreground disabled:hover:text-foreground/70",
              segmentClassName,
            )}
          >
            <span className="relative z-10 block">
              <span className="flex items-center justify-center gap-1.5">
                {o.icon}
                {iconOnly ? null : <span className="truncate">{o.label}</span>}
                {o.trailing}
              </span>
              {o.desc ? (
                <span
                  className={cn(
                    "mt-0.5 block text-[0.6875rem] font-normal transition-colors duration-200",
                    selected ? "text-primary-foreground" : "text-foreground/70",
                  )}
                >
                  {o.desc}
                </span>
              ) : null}
            </span>
          </button>
        );
        if (!o.tip) return button;
        return (
          <Tooltip key={o.value}>
            <TooltipTrigger asChild>{button}</TooltipTrigger>
            <TooltipContent className="max-w-64 text-center leading-relaxed" dir={getActiveDir()}>
              {o.tip}
            </TooltipContent>
          </Tooltip>
        );
      })}
    </div>
  );
}
