"use client";

import * as React from "react";
import { DropdownMenu as DropdownMenuPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import {
  menuPanelClass,
  menuRowClass,
  menuSeparatorClass,
} from "@/shared/ui/primitives/menu-surface";
import { useSafeTriangle } from "@/shared/ui/primitives/safe-triangle";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

// The shared menu look, with the size and origin that Radix measured for this primitive.
const panelClass = cn(
  menuPanelClass,
  "origin-(--radix-dropdown-menu-content-transform-origin) max-h-(--radix-dropdown-menu-content-available-height)",
);

// The chat model picker keeps the earlier look: rounded corners, a scale-and-blur
// entrance (`.bui-menu-classic`) and a plain fill on the lit row. It is a panel,
// not a list of choices, so the shared menu style does not apply to it.
const classicPanelClass = cn(
  "bui-menu-classic origin-(--radix-dropdown-menu-content-transform-origin)",
  "flex flex-col gap-1 rounded-soft border border-border bg-card p-2.5 shadow-[var(--shadow-float)] [&>*]:shrink-0",
  "outline-none",
  "max-h-(--radix-dropdown-menu-content-available-height) overflow-y-auto overscroll-contain",
);

function DropdownMenu({ ...props }: React.ComponentProps<typeof DropdownMenuPrimitive.Root>) {
  return <DropdownMenuPrimitive.Root data-slot="dropdown-menu" {...props} />;
}

function DropdownMenuTrigger({
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Trigger>) {
  return <DropdownMenuPrimitive.Trigger data-slot="dropdown-menu-trigger" {...props} />;
}

function DropdownMenuContent({
  className,
  children,
  sideOffset = 6,
  align = "center",
  collisionPadding = 8,
  classic = false,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Content> & {
  /** The earlier menu look, kept only for the chat model picker. */
  classic?: boolean;
}) {
  return (
    <DropdownMenuPrimitive.Portal>
      <DropdownMenuPrimitive.Content
        data-slot="dropdown-menu-content"
        sideOffset={sideOffset}
        align={align}
        collisionPadding={collisionPadding}
        className={cn(classic ? classicPanelClass : panelClass, "max-w-[calc(100vw-1rem)]", className)}
        style={{ zIndex: 50 }}
        {...props}
      >
        {!classic && <SlidingHighlight />}
        {children}
      </DropdownMenuPrimitive.Content>
    </DropdownMenuPrimitive.Portal>
  );
}

function DropdownMenuItem({
  className,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Item>) {
  return (
    <DropdownMenuPrimitive.Item
      data-slot="dropdown-menu-item"
      className={cn(menuRowClass, className)}
      {...props}
    />
  );
}

function DropdownMenuLabel({
  className,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Label>) {
  return (
    <DropdownMenuPrimitive.Label
      data-slot="dropdown-menu-label"
      className={cn(
        "px-2.5 pb-0.5 pt-1 text-xs font-medium text-muted-foreground",
        className,
      )}
      {...props}
    />
  );
}

function DropdownMenuSeparator({
  className,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Separator>) {
  return (
    <DropdownMenuPrimitive.Separator
      data-slot="dropdown-menu-separator"
      className={cn(menuSeparatorClass, className)}
      {...props}
    />
  );
}

function DropdownMenuSub({ ...props }: React.ComponentProps<typeof DropdownMenuPrimitive.Sub>) {
  return <DropdownMenuPrimitive.Sub data-slot="dropdown-menu-sub" {...props} />;
}

function DropdownMenuSubTrigger({
  className,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.SubTrigger>) {
  return (
    <DropdownMenuPrimitive.SubTrigger
      data-slot="dropdown-menu-sub-trigger"
      className={cn(menuRowClass, "data-[state=open]:bg-accent", className)}
      {...props}
    />
  );
}

function DropdownMenuSubContent({
  className,
  children,
  sideOffset = 6,
  collisionPadding = 8,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.SubContent>) {
  const safeTriangleRef = useSafeTriangle();
  return (
    <DropdownMenuPrimitive.Portal>
      <DropdownMenuPrimitive.SubContent
        data-slot="dropdown-menu-sub-content"
        ref={safeTriangleRef}
        sideOffset={sideOffset}
        collisionPadding={collisionPadding}
        className={cn(panelClass, className)}
        // Submenus only flip left/right and Radix never clamps the cross
        // axis, so on narrow viewports a fixed-width panel hangs off-screen.
        // Capping to the popper's computed available width lands the panel
        // exactly at the collision padding instead.
        style={{
          zIndex: 50,
          maxWidth: "var(--radix-dropdown-menu-content-available-width)",
        }}
        {...props}
      >
        <SlidingHighlight />
        {children}
      </DropdownMenuPrimitive.SubContent>
    </DropdownMenuPrimitive.Portal>
  );
}

export {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
  DropdownMenuSubContent,
};
