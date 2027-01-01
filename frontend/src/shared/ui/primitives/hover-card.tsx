"use client";

import * as React from "react";
import { HoverCard as HoverCardPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";

/** A card with more about a link. It opens on hover and on keyboard focus; touch follows the link. */
function HoverCard({
  openDelay = 350,
  closeDelay = 120,
  ...props
}: React.ComponentProps<typeof HoverCardPrimitive.Root>) {
  return <HoverCardPrimitive.Root openDelay={openDelay} closeDelay={closeDelay} {...props} />;
}

function HoverCardTrigger(props: React.ComponentProps<typeof HoverCardPrimitive.Trigger>) {
  return <HoverCardPrimitive.Trigger data-slot="hover-card-trigger" {...props} />;
}

function HoverCardContent({
  className,
  ...props
}: React.ComponentProps<typeof HoverCardPrimitive.Content>) {
  return (
    <HoverCardPrimitive.Portal>
      <HoverCardPrimitive.Content
        data-slot="hover-card-content"
        side="top"
        sideOffset={6}
        collisionPadding={8}
        className={cn(
          "w-80 max-w-[calc(100vw-2rem)] space-y-1 p-3 text-start text-xs",
          "animate-in fade-in-0 motion-reduce:animate-none",
          "rounded-xl border border-border/60 bg-background/95 backdrop-blur-xl shadow-[var(--shadow-float)]",
          className,
        )}
        style={{ zIndex: 50 }}
        {...props}
      />
    </HoverCardPrimitive.Portal>
  );
}

export { HoverCard, HoverCardTrigger, HoverCardContent };
