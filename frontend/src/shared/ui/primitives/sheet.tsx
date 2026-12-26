"use client";

import * as React from "react";
import { X } from "@/shared/ui/icons";
import { Dialog as SheetPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import { msg } from "@/shared/lib/messages";
import { modalScrimClass } from "./modal-scrim";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./tooltip";

function Sheet({ ...props }: React.ComponentProps<typeof SheetPrimitive.Root>) {
  return <SheetPrimitive.Root data-slot="sheet" {...props} />;
}

function SheetTrigger({ ...props }: React.ComponentProps<typeof SheetPrimitive.Trigger>) {
  return <SheetPrimitive.Trigger data-slot="sheet-trigger" {...props} />;
}

function SheetPortal({ ...props }: React.ComponentProps<typeof SheetPrimitive.Portal>) {
  return <SheetPrimitive.Portal data-slot="sheet-portal" {...props} />;
}

function SheetOverlay({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Overlay>) {
  return (
    <SheetPrimitive.Overlay
      data-slot="sheet-overlay"
      className={cn(
        modalScrimClass,
        "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:duration-(--duration-sheet-out) data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:duration-(--duration-sheet-in)",
        className,
      )}
      style={{ zIndex: 50 }}
      {...props}
    />
  );
}

function SheetContent({
  className,
  children,
  side = "right",
  showCloseButton = true,
  showOverlay = true,
  style,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Content> & {
  side?: "top" | "right" | "bottom" | "left";
  showCloseButton?: boolean;
  /** The dimming scrim behind the sheet; drop it for a non-modal sheet that leaves the page live. */
  showOverlay?: boolean;
}) {
  return (
    <SheetPortal>
      {showOverlay && <SheetOverlay />}
      <SheetPrimitive.Content
        data-slot="sheet-content"
        className={cn(
          "flex flex-col gap-4 bg-background shadow-[var(--shadow-float)] data-[state=closed]:animate-out data-[state=closed]:duration-(--duration-sheet-out) data-[state=closed]:ease-in data-[state=open]:animate-in data-[state=open]:duration-(--duration-sheet-in) data-[state=open]:ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:animate-none",
          side === "right" &&
            "w-3/4 border-l data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right sm:max-w-[min(24rem,92vw)]",
          side === "left" &&
            "w-3/4 border-r data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left sm:max-w-[min(24rem,92vw)]",
          side === "top" &&
            "h-auto max-h-[90dvh] overflow-y-auto border-b data-[state=closed]:slide-out-to-top data-[state=open]:slide-in-from-top",
          side === "bottom" &&
            "h-auto max-h-[90dvh] overflow-y-auto border-t data-[state=closed]:slide-out-to-bottom data-[state=open]:slide-in-from-bottom",
          className,
        )}
        style={{
          zIndex: 50,
          position: "fixed",
          ...(side === "right" && { top: 0, bottom: 0, right: 0, height: "100dvh" }),
          ...(side === "left" && { top: 0, bottom: 0, left: 0, height: "100dvh" }),
          ...(side === "top" && { top: 0, left: 0, right: 0 }),
          ...(side === "bottom" && { bottom: 0, left: 0, right: 0 }),
          ...style,
        }}
        {...props}
      >
        {children}
        {showCloseButton && (
          <TooltipProvider>
            <Tooltip>
              {/* The X stands on the middle of the title line: the p-4 header plus half a line of
                the h2, which is smaller on a phone. */}
              {/* The tooltip repeats the label, so screen readers must not read it twice. It opens
                only on hover: the dialog can focus this button on open, and a focus tooltip
                would then catch the first Escape. */}
              <TooltipTrigger
                asChild
                aria-describedby={undefined}
                onFocus={(event) => event.preventDefault()}
              >
                <SheetPrimitive.Close
                  data-slot="sheet-close"
                  className="close-button absolute top-[2.17rem] end-4 -translate-y-1/2 max-sm:top-8 [@media(any-pointer:coarse)]:end-2"
                >
                  <X />
                  <span className="sr-only">{msg("shared.dialog.close")}</span>
                </SheetPrimitive.Close>
              </TooltipTrigger>
              <TooltipContent>{msg("shared.dialog.close")}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )}
      </SheetPrimitive.Content>
    </SheetPortal>
  );
}

function SheetHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-header"
      className={cn("flex flex-col gap-1.5 p-4", className)}
      {...props}
    />
  );
}

function SheetTitle({ className, ...props }: React.ComponentProps<typeof SheetPrimitive.Title>) {
  return (
    <SheetPrimitive.Title
      data-slot="sheet-title"
      className={cn("font-semibold text-foreground", className)}
      {...props}
    />
  );
}

function SheetDescription({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Description>) {
  return (
    <SheetPrimitive.Description
      data-slot="sheet-description"
      className={cn("text-sm text-muted-foreground", className)}
      {...props}
    />
  );
}

export { Sheet, SheetTrigger, SheetContent, SheetHeader, SheetTitle, SheetDescription };
