"use client";

import * as React from "react";
import { ContextMenu as ContextMenuPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import { menuRowHighlight } from "@/shared/ui/primitives/menu-row";

// Shared panel chrome — mirrors DropdownMenuContent so right-click menus and
// dropdowns read as one family.
const panelClass = cn(
  "origin-(--radix-context-menu-content-transform-origin)",
  "animate-in fade-in-0 zoom-in-95",
  "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95",
  "flex flex-col gap-1 rounded-2xl border border-border bg-card p-2.5 shadow-[var(--shadow-float)] [&>*]:shrink-0",
  "outline-none",
  "max-h-(--radix-context-menu-content-available-height) max-w-[calc(100vw-1rem)] overflow-y-auto overscroll-contain",
);

const rowClass = cn(
  "flex min-h-[44px] w-full cursor-pointer select-none items-center gap-2 rounded-[10px] p-2 text-start text-sm text-foreground",
  "outline-none lg:min-h-0 any-pointer-coarse:min-h-[44px]",
  menuRowHighlight,
  "data-[disabled]:pointer-events-none data-[disabled]:opacity-50",
);

function ContextMenu({ ...props }: React.ComponentProps<typeof ContextMenuPrimitive.Root>) {
  return <ContextMenuPrimitive.Root data-slot="context-menu" {...props} />;
}

function ContextMenuTrigger({
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.Trigger>) {
  return <ContextMenuPrimitive.Trigger data-slot="context-menu-trigger" {...props} />;
}

function ContextMenuContent({
  className,
  collisionPadding = 8,
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.Content>) {
  return (
    <ContextMenuPrimitive.Portal>
      <ContextMenuPrimitive.Content
        data-slot="context-menu-content"
        collisionPadding={collisionPadding}
        className={cn(panelClass, className)}
        style={{ zIndex: 50 }}
        {...props}
      />
    </ContextMenuPrimitive.Portal>
  );
}

function ContextMenuItem({
  className,
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.Item>) {
  return (
    <ContextMenuPrimitive.Item
      data-slot="context-menu-item"
      className={cn(rowClass, className)}
      {...props}
    />
  );
}

function ContextMenuSeparator({
  className,
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.Separator>) {
  return (
    <ContextMenuPrimitive.Separator
      data-slot="context-menu-separator"
      className={cn("my-1 h-px bg-border/60", className)}
      {...props}
    />
  );
}

export {
  ContextMenu,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
};
