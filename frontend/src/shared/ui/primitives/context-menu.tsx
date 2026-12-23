"use client";

import * as React from "react";
import { ContextMenu as ContextMenuPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

// Shared panel chrome — mirrors DropdownMenuContent so right-click menus and
// dropdowns read as one family.
const panelClass = cn(
  "bui-menu origin-(--radix-context-menu-content-transform-origin)",
  "relative isolate flex flex-col gap-0.5 border border-border bg-card p-1.5 shadow-[var(--shadow-float)] [&>*]:shrink-0",
  "outline-none",
  "max-h-(--radix-context-menu-content-available-height) max-w-[calc(100vw-1rem)] overflow-y-auto overscroll-contain",
);

const rowClass = cn(
  "flex min-h-[44px] w-full cursor-pointer select-none items-center gap-2 p-2 text-start text-sm text-foreground",
  "outline-none lg:min-h-0 any-pointer-coarse:min-h-[44px]",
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
  children,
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
      >
        <SlidingHighlight />
        {children}
      </ContextMenuPrimitive.Content>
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

function ContextMenuSub({ ...props }: React.ComponentProps<typeof ContextMenuPrimitive.Sub>) {
  return <ContextMenuPrimitive.Sub data-slot="context-menu-sub" {...props} />;
}

function ContextMenuSubTrigger({
  className,
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.SubTrigger>) {
  return (
    <ContextMenuPrimitive.SubTrigger
      data-slot="context-menu-sub-trigger"
      className={cn(rowClass, "data-[state=open]:bg-accent", className)}
      {...props}
    />
  );
}

function ContextMenuSubContent({
  className,
  children,
  sideOffset = 6,
  collisionPadding = 8,
  ...props
}: React.ComponentProps<typeof ContextMenuPrimitive.SubContent>) {
  return (
    <ContextMenuPrimitive.Portal>
      <ContextMenuPrimitive.SubContent
        data-slot="context-menu-sub-content"
        sideOffset={sideOffset}
        collisionPadding={collisionPadding}
        className={cn(panelClass, className)}
        // As in DropdownMenuSubContent: Radix never clamps a submenu's cross axis.
        style={{ zIndex: 50, maxWidth: "var(--radix-context-menu-content-available-width)" }}
        {...props}
      >
        <SlidingHighlight />
        {children}
      </ContextMenuPrimitive.SubContent>
    </ContextMenuPrimitive.Portal>
  );
}

export {
  ContextMenu,
  ContextMenuSub,
  ContextMenuSubTrigger,
  ContextMenuSubContent,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
};
