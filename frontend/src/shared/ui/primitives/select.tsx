"use client";

import * as React from "react";
import { CaretDown, CaretUp, Check } from "@/shared/ui/icons";
import { Select as SelectPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import { menuSurfaceClass } from "@/shared/ui/primitives/menu-surface";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

function Select({ ...props }: React.ComponentProps<typeof SelectPrimitive.Root>) {
  return <SelectPrimitive.Root data-slot="select" {...props} />;
}

function SelectValue({ ...props }: React.ComponentProps<typeof SelectPrimitive.Value>) {
  return <SelectPrimitive.Value data-slot="select-value" {...props} />;
}

/** The closed-select look, shared with hand-rolled Popover triggers. */
const selectTriggerClass =
  "group/select-trigger flex w-fit select-none items-center justify-between gap-2 rounded-xl border border-input/90 bg-background/75 px-3 py-2 text-sm whitespace-nowrap backdrop-blur-sm cursor-pointer transform-gpu transition-[transform,background-color,color,border-color,box-shadow] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] outline-none hover:border-foreground/40 hover:bg-foreground/8 data-[state=open]:border-foreground/40 data-[state=open]:bg-foreground/8 focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transform-none motion-reduce:transition-none aria-invalid:border-destructive aria-invalid:ring-destructive/20 data-[placeholder]:text-muted-foreground *:data-[slot=select-value]:line-clamp-1 *:data-[slot=select-value]:flex *:data-[slot=select-value]:items-center *:data-[slot=select-value]:gap-2 [&>[data-slot=select-value]>span]:min-w-0 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4 [&_svg:not([class*='text-'])]:text-muted-foreground";

function SelectTrigger({
  className,
  size = "default",
  widthFor,
  children,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Trigger> & {
  size?: "sm" | "default";
  /** The label of each choice, each with a leading icon. The trigger keeps room for the longest
      one, so a pick does not change its width. */
  widthFor?: string[];
}) {
  return (
    <SelectPrimitive.Trigger
      data-slot="select-trigger"
      data-size={size}
      className={cn(
        selectTriggerClass,
        // Plain height classes (not data-[size] variants) so a caller's touch
        // height wins through tailwind-merge without !important.
        size === "sm" ? "h-8" : "h-9",
        className,
      )}
      {...props}
    >
      {widthFor ? (
        // The value and the unseen labels share one grid cell, which is as wide as the widest.
        <span className="grid min-w-0 flex-1 text-start *:col-start-1 *:row-start-1 *:min-w-0 *:overflow-hidden *:data-[slot=select-value]:flex *:data-[slot=select-value]:items-center [&>[data-slot=select-value]>span]:min-w-0">
          {children}
          {widthFor.map((label) => (
            // Drawn by CSS, so the labels are not in the trigger's text.
            <span
              key={label}
              aria-hidden
              data-label={label}
              className="invisible h-0 ps-6 before:content-[attr(data-label)]"
            />
          ))}
        </span>
      ) : (
        children
      )}
      <SelectPrimitive.Icon asChild>
        <CaretDown className="size-4 opacity-50 transition-[rotate,opacity] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] group-hover/select-trigger:opacity-100 group-data-[state=open]/select-trigger:rotate-180 group-data-[state=open]/select-trigger:opacity-100" />
      </SelectPrimitive.Icon>
    </SelectPrimitive.Trigger>
  );
}

function SelectContent({
  className,
  children,
  // "popper" anchors the menu to the trigger (drops below/above it). The Radix
  // default "item-aligned" scrolls the page to align the selected option over
  // the trigger, which visibly jumps the surrounding layout when the trigger
  // sits low on a scrollable page. Popper avoids that scroll entirely.
  position = "popper",
  align = "center",
  // The gap is an offset and not a `translate` class: the unroll animates `translate` to 0, so a
  // translated menu jumps when the animation ends.
  sideOffset = 8,
  collisionPadding = 8,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Content>) {
  return (
    <SelectPrimitive.Portal>
      <SelectPrimitive.Content
        data-slot="select-content"
        className={cn(
          // A long list scrolls inside about seven rows instead of filling the
          // screen. The menu unrolls from its trigger (`.bui-menu`). Radix
          // unmounts the menu at once on close, so it has no exit.
          menuSurfaceClass,
          "scrollbar-subtle z-50 max-h-[min(var(--radix-select-content-available-height),18rem)] min-w-[8rem] origin-(--radix-select-content-transform-origin) overflow-x-hidden overflow-y-auto text-foreground",
          position === "popper" && "max-w-(--radix-select-content-available-width)",
          className,
        )}
        style={{ zIndex: 9999 }}
        position={position}
        align={align}
        sideOffset={sideOffset}
        collisionPadding={collisionPadding}
        {...props}
      >
        <SelectScrollUpButton />
        <SelectPrimitive.Viewport
          className={cn(
            "isolate p-1.5",
            position === "popper" && "w-full min-w-[var(--radix-select-trigger-width)]",
          )}
        >
          <SlidingHighlight />
          {children}
        </SelectPrimitive.Viewport>
        <SelectScrollDownButton />
      </SelectPrimitive.Content>
    </SelectPrimitive.Portal>
  );
}

function SelectItem({
  className,
  children,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Item>) {
  // Highlight (pointer hover + keyboard) is driven entirely by Radix's
  // data-highlighted state in CSS — no imperative style mutation — so pointer
  // and keyboard navigation share one consistent, flicker-free appearance.
  // The selected row gets a clear check indicator, not just a tint.
  // The scroll margin keeps the row that the keyboard reaches clear of the scroll buttons. The
  // first and last rows have none: Radix scrolls to the active row when a button appears, and a
  // margin there would push the list back to its end and block a slow scroll.
  return (
    <SelectPrimitive.Item
      data-slot="select-item"
      className={cn(
        "scroll-my-6 [&:nth-child(1_of_[role=option])]:scroll-mt-0 [&:nth-last-child(1_of_[role=option])]:scroll-mb-0",
        "flex w-full cursor-pointer items-center justify-between gap-2 p-2 text-sm text-foreground outline-hidden select-none data-[state=checked]:font-medium data-[state=checked]:text-foreground data-[disabled]:pointer-events-none data-[disabled]:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4 [&_svg:not([class*='text-'])]:text-muted-foreground",
        className,
      )}
      {...props}
    >
      <SelectPrimitive.ItemText>{children}</SelectPrimitive.ItemText>
      <SelectPrimitive.ItemIndicator className="flex shrink-0 items-center text-primary">
        <Check className="size-4 text-primary" />
      </SelectPrimitive.ItemIndicator>
    </SelectPrimitive.Item>
  );
}

/** Over the list and not above it: Radix adds and removes these buttons during a scroll, and in
    the layout each change moved the rows. */
const scrollButtonClass =
  "absolute inset-x-0 z-10 flex cursor-default items-center justify-center bg-card py-1";

function SelectScrollUpButton({
  className,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.ScrollUpButton>) {
  return (
    <SelectPrimitive.ScrollUpButton
      data-slot="select-scroll-up-button"
      className={cn(scrollButtonClass, "top-0", className)}
      {...props}
    >
      <CaretUp className="size-4" />
    </SelectPrimitive.ScrollUpButton>
  );
}

function SelectScrollDownButton({
  className,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.ScrollDownButton>) {
  return (
    <SelectPrimitive.ScrollDownButton
      data-slot="select-scroll-down-button"
      className={cn(scrollButtonClass, "bottom-0", className)}
      {...props}
    >
      <CaretDown className="size-4" />
    </SelectPrimitive.ScrollDownButton>
  );
}

export { Select, SelectContent, SelectItem, SelectTrigger, SelectValue, selectTriggerClass };
