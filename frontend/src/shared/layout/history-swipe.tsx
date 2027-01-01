"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { ArrowLeft, ArrowRight } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { createHistorySwipe, type SwipeProgress } from "@/shared/lib/history-swipe";
import { getNavigation } from "@/shared/layout/shell-nav-controls";

interface TrackpadBridge {
  onBegin: (listener: () => void) => () => void;
  onEnd: (listener: () => void) => () => void;
  zoom: () => number;
}

interface Mark extends SwipeProgress {
  box: { left: number; top: number; width: number; height: number };
  active: boolean;
}

/**
 * Two fingers on the trackpad go back and forward in the Mac app.
 * A browser has its own gesture, so this does nothing there.
 */
export function HistorySwipe() {
  const router = useRouter();
  const [mark, setMark] = React.useState<Mark | null>(null);

  React.useEffect(() => {
    const bridge = (window as { skynetDesktop?: { trackpad?: TrackpadBridge } }).skynetDesktop?.trackpad;
    if (!bridge) return;
    const swipe = createHistorySwipe({
      can: (direction) => {
        const navigation = getNavigation();
        return !navigation || (direction === "back" ? navigation.canGoBack : navigation.canGoForward);
      },
      go: (direction) => (direction === "back" ? router.back() : router.forward()),
      show: (progress) => {
        if (progress === null) return setMark((now) => now && { ...now, active: false });
        const page = document.querySelector("main")?.getBoundingClientRect();
        const box = page
          ? { left: page.left, top: page.top, width: page.width, height: page.height }
          : { left: 0, top: 0, width: window.innerWidth, height: window.innerHeight };
        setMark({ ...progress, box, active: true });
      },
      zoom: bridge.zoom,
    });
    const stops = [bridge.onBegin(swipe.begin), bridge.onEnd(swipe.end)];
    window.addEventListener("wheel", swipe.wheel, { capture: true, passive: true });
    return () => {
      for (const stop of stops) stop();
      window.removeEventListener("wheel", swipe.wheel, { capture: true });
    };
  }, [router]);

  if (!mark) return null;
  // The sides are those of the fingers, so they do not turn in a right-to-left page.
  const back = mark.direction === "back";
  const Icon = back ? ArrowLeft : ArrowRight;
  const outside = 100 - mark.progress * 50;
  return (
    <div
      aria-hidden="true"
      data-history-swipe={mark.active ? mark.direction : "done"}
      className="pointer-events-none fixed z-40 overflow-hidden"
      style={mark.box}
    >
      <div
        className={cn(
          "absolute flex size-12 items-center rounded-full border border-border bg-popover text-popover-foreground shadow-md",
          back ? "left-0 justify-end pr-1.5" : "right-0 justify-start pl-1.5",
          !mark.active && "transition-[opacity,transform] duration-200 ease-out motion-reduce:transition-none",
        )}
        style={{
          top: `clamp(0px, calc(${mark.pointerY - mark.box.top}px - 1.5rem), calc(100% - 3rem))`,
          opacity: mark.active ? 1 : 0,
          transform: `translateX(${back ? -outside : outside}%)`,
        }}
      >
        <Icon className={cn("size-4", mark.progress < 1 && "opacity-40")} />
      </div>
    </div>
  );
}
