"use client";

import * as React from "react";
import { msg } from "@/shared/lib/messages";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import { Clock, DownloadSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";

type UpdateStatus = "none" | "downloading" | "ready" | "installing";

/** How much of the update has arrived. `total` is null when the server sends no size. */
export type UpdateProgress = { received: number; total: number | null; secondsLeft: number | null };

type UpdateBridge = {
  updateStatus: () => Promise<UpdateStatus>;
  onUpdateStatus: (listener: (status: UpdateStatus) => void) => () => void;
  installUpdate: () => Promise<void>;
  // Builds from before the app measured its own download have no progress calls.
  updateProgress?: () => Promise<UpdateProgress | null>;
  onUpdateProgress?: (listener: (progress: UpdateProgress | null) => void) => () => void;
};

/** "Remind me in one hour" stores the time the ready button shows again. */
export const UPDATE_REMINDER_KEY = "skynet-update-reminder-at-ms";
const REMIND_AFTER_MS = 60 * 60 * 1000;

// Only the Mac app's preload has these calls; the web app has no bridge.
function updateBridge(): UpdateBridge | null {
  const bridge = (window as { skynetDesktop?: Partial<UpdateBridge> }).skynetDesktop;
  if (!bridge?.updateStatus || !bridge.onUpdateStatus || !bridge.installUpdate) return null;
  return bridge as UpdateBridge;
}

/** The share of the download that arrived, from 0 to 1, or null when the size is unknown. */
export function updateFraction(progress: UpdateProgress | null): number | null {
  if (!progress?.total) return null;
  return Math.max(0, Math.min(1, progress.received / progress.total));
}

// 1 MB is 1,000,000 bytes, the same unit as the CLI update tooltip.
function formatMegabytes(bytes: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: "megabyte",
    maximumFractionDigits: 0,
  }).format(bytes / 1_000_000);
}

/** "2 min" or "15 sec": whole minutes from one minute up, else seconds rounded up to five. */
export function formatTimeLeft(seconds: number, locale: string): string {
  const [value, unit] =
    seconds >= 60
      ? [Math.ceil(seconds / 60), "minute"]
      : [Math.max(5, Math.ceil(seconds / 5) * 5), "second"];
  return new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "short" }).format(value);
}

/** The tooltip while the update downloads, for example "Downloading update: 12 MB of 40 MB (30%) · about 2 min left". */
export function updateProgressLabel(
  progress: UpdateProgress | null,
  locale: string,
): string | null {
  const fraction = updateFraction(progress);
  if (progress?.total == null || fraction === null) return null;
  const params = {
    done: formatMegabytes(progress.received, locale),
    total: formatMegabytes(progress.total, locale),
    percent: new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }).format(
      fraction,
    ),
  };
  // At 100% Squirrel still unpacks and checks the bundle, so a time left would be wrong.
  if (progress.secondsLeft === null || fraction >= 1) return msg("app.update.progress", params);
  return msg("app.update.progress_time", {
    ...params,
    time: formatTimeLeft(progress.secondsLeft, locale),
  });
}

function storedReminder(): number {
  try {
    const at = Number(window.localStorage.getItem(UPDATE_REMINDER_KEY));
    return Number.isFinite(at) ? at : 0;
  } catch {
    return 0;
  }
}

/** A ring that fills as the download arrives; with no known size it spins as a short arc. */
function ProgressRing({ fraction }: { fraction: number | null }) {
  const radius = 6;
  const length = 2 * Math.PI * radius;
  return (
    <svg
      viewBox="0 0 16 16"
      className={cn("size-4 -rotate-90", fraction === null && "motion-safe:animate-spin")}
      aria-hidden="true"
    >
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        className="opacity-20"
      />
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={length}
        strokeDashoffset={length * (1 - (fraction ?? 0.25))}
        className="text-primary transition-[stroke-dashoffset] duration-500 ease-out motion-reduce:transition-none"
      />
    </svg>
  );
}

/**
 * The Mac app's update control at the end of the account row, in the style of
 * the CLI update button: an outlined download button when the update is
 * ready, and a progress ring while it downloads or installs. It renders
 * nothing in the web app.
 */
export function UpdateButton({ tooltipSide = "top" }: { tooltipSide?: "top" | "right" | "left" }) {
  const [bridge, setBridge] = React.useState<UpdateBridge | null>(null);
  const [status, setStatus] = React.useState<UpdateStatus>("none");
  const [progress, setProgress] = React.useState<UpdateProgress | null>(null);
  const [remindAt, setRemindAt] = React.useState(0);
  const [now, setNow] = React.useState(0);

  React.useEffect(() => {
    const found = updateBridge();
    if (!found) return;
    setBridge(found);
    setRemindAt(storedReminder());
    setNow(Date.now());
    let live = true;
    const off = found.onUpdateStatus(setStatus);
    const offProgress = found.onUpdateProgress?.(setProgress);
    void found.updateStatus().then((current) => {
      if (live) setStatus(current);
    });
    void found.updateProgress?.().then((current) => {
      if (live) setProgress(current);
    });
    return () => {
      live = false;
      off();
      offProgress?.();
    };
  }, []);

  // A reminder hides the ready button until its time comes.
  React.useEffect(() => {
    if (remindAt <= now) return;
    const timer = window.setTimeout(() => setNow(Date.now()), remindAt - now);
    return () => window.clearTimeout(timer);
  }, [remindAt, now]);

  if (!bridge || status === "none") return null;

  const ready = status === "ready";
  if (ready && remindAt > now) return null;

  const label = ready
    ? msg("app.update.label")
    : msg(status === "downloading" ? "app.update.downloading" : "app.update.installing");
  const downloading = status === "downloading";
  const detail = downloading ? updateProgressLabel(progress, getActiveIntlLocale()) : null;

  const remindLater = () => {
    const at = Date.now() + REMIND_AFTER_MS;
    try {
      window.localStorage.setItem(UPDATE_REMINDER_KEY, String(at));
    } catch {
      // Without storage the reminder lasts until the page reloads.
    }
    setNow(Date.now());
    setRemindAt(at);
  };

  return (
    <ContextMenu>
      <Tooltip>
        <ContextMenuTrigger asChild disabled={!ready}>
          <TooltipTrigger asChild>
            {/* Not `disabled`: a disabled button gets no hover, so its tooltip would not open. */}
            <Button
              size="icon-sm"
              variant="outline"
              aria-label={label}
              aria-disabled={!ready || undefined}
              onClick={ready ? () => void bridge.installUpdate() : undefined}
              className={cn("shrink-0", !ready && "cursor-default")}
            >
              <IconSwap id={ready ? "ready" : "busy"}>
                {ready ? (
                  <DownloadSimple className="size-4" aria-hidden="true" />
                ) : (
                  <ProgressRing fraction={downloading ? updateFraction(progress) : null} />
                )}
              </IconSwap>
            </Button>
          </TooltipTrigger>
        </ContextMenuTrigger>
        <TooltipContent
          side={tooltipSide}
          dir={ready ? undefined : getActiveDir()}
          className={ready ? undefined : "max-w-none whitespace-nowrap"}
        >
          {ready ? msg("app.update.tooltip") : (detail ?? label)}
        </TooltipContent>
      </Tooltip>
      <ContextMenuContent>
        <ContextMenuItem onSelect={remindLater}>
          <Clock className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          {msg("app.update.remind_later")}
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  );
}
