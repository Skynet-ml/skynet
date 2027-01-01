"use client";

/*
 * The small window that shows the page of the chat's agent while no Browser tab is on screen.
 * The desktop app draws the native page over the box in it, so buttons and the resize corner
 * stay outside that box.
 */

import * as React from "react";
import { createPortal } from "react-dom";

import { useEngineInLinux } from "@/features/computer-links/wsl-bridge";
import { useBrowserPrefs } from "@/shared/lib/browser-prefs";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Globe, SidebarSimple, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { answerAsked, dismissFloat, useFloatState } from "../lib/browser-float";
import {
  pageLabel,
  type BrowserBridge,
  type BrowserPage,
} from "../tabs/browser-state";
import { pagesBridge } from "../tabs/pages-bridge";
import { useBrowserState, useFloatingOpen, usePageBounds } from "../tabs/browser-tab";

const START_WIDTH = 360;
const MIN_WIDTH = 240;
const GAP = 12;
const STEP = 16;
/** The rows around the page: the title row, and the strip that holds the resize corner. */
const ROWS = 36 + 16;
const NOTE = 25;

interface Place {
  x: number;
  y: number;
  width: number;
}

const heightOf = (width: number) => Math.round((width * 9) / 16) + ROWS;

/** Keeps the whole window inside the view, and not smaller than its buttons need. */
export function fitFloat(place: Place, view: { width: number; height: number }): Place {
  const fit = (value: number, min: number, max: number) =>
    Math.min(Math.max(value, min), Math.max(min, max));
  const tallest = ((view.height - GAP * 2 - ROWS - NOTE) * 16) / 9;
  const width = fit(place.width, MIN_WIDTH, Math.min(view.width - GAP * 2, tallest));
  return {
    width,
    x: fit(place.x, GAP, view.width - width - GAP),
    y: fit(place.y, GAP, view.height - heightOf(width) - NOTE - GAP),
  };
}

const view = () => ({ width: window.innerWidth, height: window.innerHeight });

/** The agent's page over this chat. Nothing while a Browser tab shows, or in a web browser. */
export function FloatingBrowser({
  chatId,
  onOpenTab,
}: {
  chatId: string | null;
  onOpenTab: () => void;
}) {
  const [bridge, setBridge] = React.useState<BrowserBridge | null>(null);
  const inLinux = useEngineInLinux();
  React.useEffect(() => {
    const found = isLocalMode() && inLinux !== undefined ? pagesBridge(chatId) : null;
    // A desktop app without the settings cannot draw a small page.
    setBridge(found?.setDefaults ? found : null);
  }, [chatId, inLinux]);
  if (!bridge || !chatId) return null;
  return <Follow bridge={bridge} chatId={chatId} onOpenTab={onOpenTab} />;
}

function Follow({
  bridge,
  chatId,
  onOpenTab,
}: {
  bridge: BrowserBridge;
  chatId: string;
  onOpenTab: () => void;
}) {
  const { floatingPreview } = useBrowserPrefs();
  const { state, loaded } = useBrowserState(bridge);
  const { pane, left, dismissed, answered } = useFloatState();
  const page = state.tabs.find((tab) => tab.active);
  const asked = page?.asked !== undefined && answered?.get(page.tabId) !== page.asked;
  React.useEffect(() => {
    if (!loaded) return;
    if (!answered) answerAsked(state.tabs);
    else if (pane && page && asked) answerAsked([page]);
  }, [loaded, answered, state.tabs, pane, page, asked]);
  if (pane || !page || !pageLabel(page)) return null;
  // What the agent itself asks to show floats also with the setting off, or after the user closed it.
  if (!(answered && asked && page.chat === chatId)) {
    if (!floatingPreview || dismissed.has(page.tabId)) return null;
    const agents = page.agent && page.chat === chatId && !page.quiet;
    if (!agents && !(left?.tabId === page.tabId && left.chat === chatId)) return null;
  }
  return (
    <Window
      bridge={bridge}
      page={page}
      driving={state.driving === page.tabId}
      onOpenTab={onOpenTab}
    />
  );
}

function Window({
  bridge,
  page,
  driving,
  onOpenTab,
}: {
  bridge: BrowserBridge;
  page: BrowserPage;
  driving: boolean;
  onOpenTab: () => void;
}) {
  const box = React.useRef<HTMLDivElement>(null);
  const covered = useFloatingOpen();
  usePageBounds(bridge, box, !covered, true);
  const [place, setPlace] = React.useState<Place>(() =>
    fitFloat({ x: view().width, y: 72, width: START_WIDTH }, view()),
  );
  React.useEffect(() => {
    const fit = () => setPlace((old) => fitFloat(old, view()));
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, []);
  const [drag, setDrag] = React.useState<{
    x: number;
    y: number;
    place: Place;
    size: boolean;
  } | null>(null);
  const follow = (size: boolean) => ({
    onPointerDown: (event: React.PointerEvent<HTMLElement>) => {
      if ((event.target as HTMLElement).closest("button")) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      setDrag({ x: event.clientX, y: event.clientY, place, size });
    },
    onPointerMove: (event: React.PointerEvent<HTMLElement>) => {
      if (!drag || drag.size !== size) return;
      const [dx, dy] = [event.clientX - drag.x, event.clientY - drag.y];
      const { x, y, width } = drag.place;
      setPlace(fitFloat(size ? { x, y, width: width + dx } : { x: x + dx, y: y + dy, width }, view()));
    },
    onPointerUp: () => setDrag(null),
    onPointerCancel: () => setDrag(null),
    onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => {
      if (event.target !== event.currentTarget) return;
      const move = {
        ArrowLeft: [-STEP, 0],
        ArrowRight: [STEP, 0],
        ArrowUp: [0, -STEP],
        ArrowDown: [0, STEP],
      }[event.key];
      if (!move) return;
      event.preventDefault();
      const [dx, dy] = move as [number, number];
      setPlace(({ x, y, width }) =>
        fitFloat(size ? { x, y, width: width + dx + dy } : { x: x + dx, y: y + dy, width }, view()),
      );
    },
  });
  return createPortal(
    <section
      aria-label={msg("agent.browser.floating")}
      className="fixed z-[48] flex flex-col border border-border bg-background shadow-lg"
      // The place is in pixels from the left in both directions of text.
      style={{
        left: place.x,
        top: place.y,
        width: place.width,
        height: heightOf(place.width) + (driving ? NOTE : 0),
      }}
    >
      <div
        role="group"
        tabIndex={0}
        aria-label={msg("devices.float_move")}
        className="flex h-9 shrink-0 cursor-grab touch-none items-center gap-1 border-b border-border bg-[var(--surface-1)] px-2 outline-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing"
        {...follow(false)}
      >
        <Globe className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <bdi className="min-w-0 flex-1 truncate text-[13px]">{pageLabel(page)}</bdi>
        <TooltipButton tooltip={msg("devices.float_to_tab")}>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={msg("devices.float_to_tab")}
            onClick={onOpenTab}
          >
            <SidebarSimple aria-hidden />
          </Button>
        </TooltipButton>
        <TooltipButton tooltip={msg("devices.float_close")}>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={msg("devices.float_close")}
            onClick={() => dismissFloat(page)}
          >
            <X aria-hidden />
          </Button>
        </TooltipButton>
      </div>
      {driving && (
        <p
          role="status"
          className="h-[25px] shrink-0 truncate border-b border-border px-3 py-1 text-xs text-muted-foreground"
        >
          {msg("agent.browser.using_tab")}
        </p>
      )}
      <div ref={box} className="min-h-0 flex-1" />
      <div className="relative h-4 shrink-0 border-t border-border">
        <div
          role="group"
          tabIndex={0}
          aria-label={msg("devices.float_resize")}
          className="absolute bottom-0 right-0 size-4 cursor-nwse-resize touch-none border-b-2 border-r-2 border-muted-foreground/50 outline-none focus-visible:border-ring"
          {...follow(true)}
        />
      </div>
    </section>,
    document.body,
  );
}
