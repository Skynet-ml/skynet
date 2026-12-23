"use client";

import * as React from "react";
import { Tooltip as TooltipPrimitive } from "radix-ui";

import { cn } from "@/shared/lib/utils";

const TooltipTriggerContext = React.createContext(false);

// The trigger of an open tooltip and the last mouse position over it.
interface TooltipAnchor {
  trigger: Element | null;
  point: { x: number; y: number } | null;
}

// Records the trigger; a `point` of `undefined` keeps the last mouse position.
type TrackAnchor = (trigger: Element, point?: TooltipAnchor["point"]) => void;

const TooltipAnchorContext = React.createContext<TrackAnchor | null>(null);

// How often an open tooltip checks that the mouse is still on its trigger.
const HOVER_CHECK_MS = 150;

// One behavior for every tooltip. It opens at once on a mouse hover or a
// keyboard focus. It stays open only while the mouse is on its trigger, so
// the content is not hoverable and the tooltip closes at once on a leave.
function TooltipProvider({
  delayDuration = 0,
  disableHoverableContent = true,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Provider>) {
  return (
    <TooltipPrimitive.Provider
      data-slot="tooltip-provider"
      delayDuration={delayDuration}
      disableHoverableContent={disableHoverableContent}
      {...props}
    />
  );
}

/**
 * The tooltip root. Radix opens it; this root also closes it when the mouse
 * is no longer on the trigger.
 *
 * Radix closes a tooltip only on a pointerleave. No pointerleave comes when
 * the trigger moves under a still cursor, becomes disabled, goes under an
 * overlay or leaves the page. So an open tooltip checks the element under
 * the last mouse position, on each mouse move and on a short timer. A
 * tooltip that a keyboard focus opened stays open until the blur.
 */
function Tooltip({
  open: openProp,
  defaultOpen = false,
  onOpenChange,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Root>) {
  const [innerOpen, setInnerOpen] = React.useState(defaultOpen);
  const open = openProp ?? innerOpen;
  const anchor = React.useRef<TooltipAnchor>({ trigger: null, point: null });
  const onOpenChangeRef = React.useRef(onOpenChange);
  React.useEffect(() => {
    onOpenChangeRef.current = onOpenChange;
  });
  const track = React.useCallback<TrackAnchor>((trigger, point) => {
    anchor.current.trigger = trigger;
    if (point !== undefined) anchor.current.point = point;
  }, []);
  const setOpen = React.useCallback((next: boolean) => {
    setInnerOpen(next);
    onOpenChangeRef.current?.(next);
  }, []);

  React.useEffect(() => {
    // jsdom has no hit test; the unit tests keep the plain Radix behavior.
    if (!open || typeof document.elementFromPoint !== "function") return;
    const close = () => setOpen(false);
    const check = () => {
      const { trigger, point } = anchor.current;
      if (!trigger) return;
      if (!trigger.isConnected) return close();
      if (isKeyboardFocus(trigger) || !point) return;
      const under = document.elementFromPoint(point.x, point.y);
      if (!under || !trigger.contains(under)) close();
    };
    const onMove = (event: PointerEvent) => {
      if (event.pointerType !== "mouse") return;
      anchor.current.point = { x: event.clientX, y: event.clientY };
      check();
    };
    document.addEventListener("pointermove", onMove, true);
    window.addEventListener("blur", close);
    const timer = window.setInterval(check, HOVER_CHECK_MS);
    return () => {
      document.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("blur", close);
      window.clearInterval(timer);
    };
  }, [open, setOpen]);

  return (
    <TooltipAnchorContext.Provider value={track}>
      <TooltipPrimitive.Root data-slot="tooltip" open={open} onOpenChange={setOpen} {...props} />
    </TooltipAnchorContext.Provider>
  );
}

/** True when the focused element shows a keyboard focus ring. */
function isKeyboardFocus(el: Element): boolean {
  try {
    return el.matches(":focus-visible");
  } catch {
    return true;
  }
}

function TooltipTrigger({
  onFocus,
  onPointerEnter,
  onPointerMove,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Trigger>) {
  const trackAnchor = React.useContext(TooltipAnchorContext);
  const track = (event: React.PointerEvent<HTMLButtonElement>) =>
    trackAnchor?.(
      event.currentTarget,
      event.pointerType === "mouse" ? { x: event.clientX, y: event.clientY } : null,
    );
  return (
    <TooltipTriggerContext.Provider value>
      <TooltipPrimitive.Trigger
        data-slot="tooltip-trigger"
        onPointerEnter={(event) => {
          track(event);
          onPointerEnter?.(event);
        }}
        onPointerMove={(event) => {
          track(event);
          onPointerMove?.(event);
        }}
        onFocus={(event) => {
          trackAnchor?.(event.currentTarget);
          onFocus?.(event);
          // Radix opens on every focus. A closing menu or dialog gives focus
          // back to its trigger, so the tooltip showed with no hover. Only a
          // keyboard focus opens it now; a prevented event skips Radix's handler.
          // A menu closed with the keyboard returns a keyboard focus, so that one still opens it.
          if (!isKeyboardFocus(event.currentTarget)) event.preventDefault();
        }}
        {...props}
      />
    </TooltipTriggerContext.Provider>
  );
}

function useTooltipTriggerContext() {
  return React.useContext(TooltipTriggerContext);
}

// BoardUI tooltip (SKY-263): an ink fill (where the Claude app uses gray, Gilad 2026-12-22), a
// filled caret, and a short scale-and-blur entrance (`.bui-tooltip` in
// boardui.css). Radix rotates the caret for each side.
function TooltipContent({
  className,
  sideOffset = 10,
  collisionPadding = 8,
  arrow = true,
  children,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Content> & {
  /** Draw the caret that points at the trigger. */
  arrow?: boolean;
}) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Content
        data-slot="tooltip-content"
        sideOffset={sideOffset}
        collisionPadding={collisionPadding}
        className={cn(
          "bui-tooltip max-w-[min(240px,var(--radix-tooltip-content-available-width))] break-words",
          "w-fit origin-(--radix-tooltip-content-transform-origin) rounded-lg bg-ink-fill px-2.5 py-1.5 text-xs font-medium text-pretty text-on-ink-fill shadow-[var(--shadow-float)]",
          // Tooltip bodies use muted and foreground text; repoint them so they read on the ink fill.
          "[--foreground:var(--on-ink-fill)] [--muted-foreground:color-mix(in_srgb,var(--on-ink-fill)_75%,transparent)]",
          className,
        )}
        style={{ zIndex: 50 }}
        {...props}
      >
        {children}
        {arrow && (
          <TooltipPrimitive.Arrow asChild width={12} height={7}>
            <svg
              viewBox="0 0 12 7"
              className="overflow-visible fill-ink-fill drop-shadow-[0_1px_1px_rgb(0_0_0/0.05)]"
              style={{ zIndex: 50, transform: "translateY(-1px)" }}
            >
              <path d="M0 0 L6 6 L12 0" />
            </svg>
          </TooltipPrimitive.Arrow>
        )}
      </TooltipPrimitive.Content>
    </TooltipPrimitive.Portal>
  );
}

export { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider, useTooltipTriggerContext };
