"use client";

import type { ComponentProps, ReactNode } from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { MagnifyingGlass, X } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD, TOUCH_FIELD_SM } from "@/shared/ui/touch";

/**
 * The frame of every search bar in the app, the header's "Search everything" button included.
 * Change the corner radius here and all of them follow.
 */
export const SEARCH_BAR_CLASS =
  "rounded-[10px] border border-border/70 bg-background/80 text-muted-foreground transition-[background-color,border-color,color,box-shadow] duration-150 hover:border-border hover:bg-accent/50 motion-reduce:transition-none";

const SIZE_CLASS = {
  sm: TOUCH_FIELD_SM,
  default: TOUCH_FIELD,
  lg: "h-11",
};

/**
 * The app's one search bar: a leading magnifier that turns into a spinner while ``busy``,
 * the field, and a clear button when ``onClear`` is given and there is text.
 * ``className`` styles the frame. ``children`` sit at the end of the bar.
 */
export function SearchInput({
  size = "default",
  busy = false,
  onClear,
  className,
  children,
  ...props
}: Omit<ComponentProps<"input">, "size" | "children"> & {
  size?: keyof typeof SIZE_CLASS;
  busy?: boolean;
  onClear?: () => void;
  children?: ReactNode;
}) {
  return (
    <div
      data-search-bar
      // The frame is part of the field: a press beside the text puts the caret in it.
      onMouseDown={(event) => {
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        event.currentTarget.querySelector("input")?.focus();
      }}
      className={cn(
        SEARCH_BAR_CLASS,
        SIZE_CLASS[size],
        "group/search relative flex w-full min-w-0 shrink-0 cursor-text items-center gap-1.5 ps-2.5 pe-1 has-[input:focus]:border-primary/50 has-[input:focus]:bg-background has-[input:focus]:ring-2 has-[input:focus]:ring-primary/15 has-[input:disabled]:pointer-events-none has-[input:disabled]:opacity-50",
        className,
      )}
    >
      <span
        className="pointer-events-none inline-flex size-4 shrink-0 items-center justify-center transition-colors duration-150 group-hover/search:text-primary group-has-[input:focus]/search:text-primary"
        aria-hidden="true"
      >
        {busy ? <Spinner size="sm" /> : <MagnifyingGlass className="size-4" />}
      </span>
      <input
        type="text"
        inputMode="search"
        autoComplete="off"
        spellCheck={false}
        dir="auto"
        {...props}
        className="h-full min-w-0 flex-1 bg-transparent pe-1.5 text-start text-base tracking-tight text-foreground outline-none placeholder:text-start placeholder:text-muted-foreground sm:text-[0.8rem] [&::-webkit-search-cancel-button]:hidden"
      />
      {onClear && !!props.value && (
        <TooltipButton tooltip={msg("search.clear")}>
          <button
            type="button"
            // Keeps the caret in the field.
            onMouseDown={(event) => event.preventDefault()}
            onClick={(event) => {
              // The button goes away with the text, so a keyboard press must not lose the focus.
              event.currentTarget.closest("[data-search-bar]")?.querySelector("input")?.focus();
              onClear();
            }}
            aria-label={msg("search.clear")}
            className="inline-flex shrink-0 cursor-pointer items-center justify-center rounded-md text-muted-foreground transition-colors duration-150 max-lg:-me-1 max-lg:size-[44px] lg:size-6 lg:hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/35 motion-reduce:transition-none"
          >
            <X className="size-3.5" aria-hidden="true" />
          </button>
        </TooltipButton>
      )}
      {children}
    </div>
  );
}
