"use client";

import * as React from "react";
import { X } from "@/shared/ui/icons";
import { Dialog as DialogPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import { Button } from "./button";
import { msg } from "@/shared/lib/messages";
import { anchorPageStepBack } from "@/shared/lib/page-step-back";
import { modalScrimClass } from "./modal-scrim";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./tooltip";

function Dialog({ ...props }: React.ComponentProps<typeof DialogPrimitive.Root>) {
  return <DialogPrimitive.Root data-slot="dialog" {...props} />;
}

function DialogPortal({ ...props }: React.ComponentProps<typeof DialogPrimitive.Portal>) {
  return <DialogPrimitive.Portal data-slot="dialog-portal" {...props} />;
}

/** Mounted with the overlay, so it runs once for each open, before the first frame. */
function PageStepBackAnchor() {
  React.useLayoutEffect(anchorPageStepBack, []);
  return null;
}

function DialogOverlay({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Overlay>) {
  return (
    <DialogPrimitive.Overlay
      data-slot="dialog-overlay"
      className={cn(
        modalScrimClass,
        "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:duration-(--duration-dialog-out) data-[state=closed]:ease-in data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:duration-(--duration-dialog-in) data-[state=open]:ease-out",
        className,
      )}
      style={{ zIndex: 50 }}
      {...props}
    >
      <PageStepBackAnchor />
    </DialogPrimitive.Overlay>
  );
}

function DialogContent({
  className,
  children,
  showCloseButton = true,
  onInteractOutside,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  showCloseButton?: boolean;
}) {
  return (
    <DialogPortal data-slot="dialog-portal">
      <DialogOverlay />
      <DialogPrimitive.Content
        data-slot="dialog-content"
        className={cn(
          // Capped to the dynamic viewport so short and mobile screens never
          // push the actions off-screen; a dialog with its own fixed header and
          // footer overrides the overflow and scrolls its middle instead.
          "max-h-[calc(100dvh-2rem)] overflow-y-auto overscroll-contain",
          "fixed grid w-full max-w-[calc(100%-2rem)] gap-5 rounded-xl border bg-background p-6 shadow-[var(--shadow-float)] outline-none sm:max-w-[min(32rem,92vw)]",
          // One open and close motion for every dialog: it rises a little and
          // settles in on an ease-out curve, and leaves faster than it came.
          "data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-[0.96] data-[state=open]:slide-in-from-bottom-2 data-[state=open]:duration-(--duration-dialog-in) data-[state=open]:ease-[cubic-bezier(0.16,1,0.3,1)]",
          "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-[0.98] data-[state=closed]:duration-(--duration-dialog-out) data-[state=closed]:ease-in",
          "motion-reduce:[--tw-enter-scale:1] motion-reduce:[--tw-enter-translate-y:0] motion-reduce:[--tw-exit-scale:1]",
          // The close X sits in the top end corner (top-left in RTL); the header keeps clear of it.
          // Its middle stands on the middle of the first title line: the p-6 top plus half a
          // line. A header with another padding sets its own --dialog-close-y, and a dialog
          // with no visible title keeps the X in the corner.
          showCloseButton &&
            "[--dialog-close-y:2.217rem] [&:has([data-slot=dialog-title].sr-only)]:[--dialog-close-y:1.875rem] [&>[data-slot=dialog-header]]:pe-6 [@media(any-pointer:coarse)]:[&>[data-slot=dialog-header]]:pe-8",
          className,
        )}
        // Centred with `translate`, not `transform`: the open and close
        // keyframes animate `transform`, and would drop the centring mid-motion.
        style={{ zIndex: 50, top: "50%", left: "50%", translate: "-50% -50%" }}
        // Non-Radix portals (e.g. the excel-filter dropdown) mount on
        // document.body, so Radix sees clicks inside them as "outside" and
        // would dismiss the dialog. Portals marked modal-safe opt out.
        onInteractOutside={(event) => {
          const target = event.target as Element | null;
          if (target?.closest?.("[data-modal-safe-portal]")) {
            event.preventDefault();
            return;
          }
          onInteractOutside?.(event);
        }}
        {...props}
      >
        {children}
        {showCloseButton && (
          <TooltipProvider>
            <Tooltip>
              {/* The tooltip repeats the label, so screen readers must not read it twice. It opens
                only on hover: the dialog can focus this button on open, and a focus tooltip
                would then catch the first Escape. */}
              <TooltipTrigger
                asChild
                aria-describedby={undefined}
                onFocus={(event) => event.preventDefault()}
              >
                <DialogPrimitive.Close
                  data-slot="dialog-close"
                  className="close-button absolute top-(--dialog-close-y) end-4 -translate-y-1/2 [@media(any-pointer:coarse)]:end-2"
                >
                  <X />
                  <span className="sr-only">{msg("shared.dialog.close")}</span>
                </DialogPrimitive.Close>
              </TooltipTrigger>
              <TooltipContent>{msg("shared.dialog.close")}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )}
      </DialogPrimitive.Content>
    </DialogPortal>
  );
}

function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-header"
      className={cn("flex flex-col gap-2 text-start", className)}
      {...props}
    />
  );
}

function DialogFooter({
  className,
  showCloseButton = false,
  children,
  ...props
}: React.ComponentProps<"div"> & {
  showCloseButton?: boolean;
}) {
  return (
    <div
      data-slot="dialog-footer"
      // The actions sit in a tinted band that bleeds to the edges of
      // DialogContent's p-6. A dialog with p-0 passes mx-0 mt-0 mb-0.
      className={cn(
        "-mx-6 -mb-6 mt-1 grid grid-cols-2 gap-1.5 border-t border-[var(--border-subtle)] bg-[var(--surface-2)] px-6 py-3.5 [&_[data-slot=button]]:min-h-[44px] [&_[data-slot=button]]:w-full [&_[data-slot=button]]:justify-center lg:[&_[data-slot=button]]:min-h-0",
        className,
      )}
      {...props}
    >
      {children}
      {showCloseButton && (
        <DialogPrimitive.Close asChild>
          <Button variant="outline">{msg("shared.dialog.close")}</Button>
        </DialogPrimitive.Close>
      )}
    </div>
  );
}

function DialogTitle({ className, ...props }: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn("text-lg leading-snug font-semibold", className)}
      {...props}
    />
  );
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn("text-sm leading-relaxed text-[var(--text-2)]", className)}
      {...props}
    />
  );
}

export { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle };
