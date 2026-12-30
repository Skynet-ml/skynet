"use client";

import * as React from "react";
import { IconSwap } from "@/shared/ui/icon-swap";
import { FastForward, Pause, Play, PlayPause } from "@/shared/ui/icons";
import { formatMsg } from "@/shared/lib/messages";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { cn } from "@/shared/lib/utils";
import { isModLetter, reachesControl } from "@/shared/ui/agent/composer-keys";

import { CHAT_MODES, CHAT_MODE_DESCRIPTION, CHAT_MODE_HUE, CHAT_MODE_LABEL } from "@/shared/lib/chat-mode";
import type { ChatMode } from "../lib/types";

interface ChatModeControlProps {
  mode: ChatMode;
  onChange: (mode: ChatMode) => void;
  /** The modes on offer, from strict to free. */
  modes?: readonly ChatMode[];
  className?: string;
}

// A media scale from strict to free: pause asks first, play-pause accepts
// edits, play runs the routine steps, fast-forward runs everything.
const ICONS: Record<ChatMode, React.ComponentType<{ className?: string }>> = {
  supervised: Pause,
  auto_accept_edits: PlayPause,
  auto: Play,
  full_access: FastForward,
};

/** The composer's permission button: a tap moves to the next mode, the tooltip lists the modes on offer. */
export function ChatModeControl({ mode, onChange, modes = CHAT_MODES, className }: ChatModeControlProps) {
  const Icon = ICONS[mode];
  const label = CHAT_MODE_LABEL[mode]();
  // A focused button's new name is not read reliably, so a tap also writes
  // the new mode to a live region. It stays empty until the first tap.
  const [announce, setAnnounce] = React.useState(false);
  const buttonRef = React.useRef<HTMLButtonElement>(null);
  // Cmd/Ctrl+Shift+A is a tap from anywhere on the page.
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isModLetter(e, "a", true) || !reachesControl(e, buttonRef.current)) return;
      e.preventDefault();
      buttonRef.current?.click();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            ref={buttonRef}
            type="button"
            onClick={() => {
              setAnnounce(true);
              onChange(modes[(modes.indexOf(mode) + 1) % modes.length] ?? "supervised");
            }}
            aria-label={formatMsg("agent.mode.trigger", { mode: label })}
            className={cn(
              FOCUS_RING,
              "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 inline-flex size-7 shrink-0 items-center justify-center rounded-soft",
              "press duration-150 ease-out motion-reduce:transition-none hover:bg-accent/60 cursor-pointer [@media(hover:none)_and_(pointer:coarse)]:size-11",
              className,
            )}
            style={{ color: CHAT_MODE_HUE[mode] }}
          >
            {/* Only the icon shows; the name is in the aria-label and the tooltip. */}
            <IconSwap id={mode}>
              <Icon className="size-4" aria-hidden="true" />
            </IconSwap>
          </button>
        </TooltipTrigger>
        <TooltipContent
          side="top"
          className="w-max max-w-[min(20rem,var(--radix-tooltip-content-available-width))] px-2 py-1.5 text-start text-wrap font-normal"
        >
          <ul className="space-y-1">
            {modes.map((m) => {
              const ModeIcon = ICONS[m];
              const active = m === mode;
              return (
                <li
                  key={m}
                  className={cn(
                    "flex items-start gap-1.5 leading-tight",
                    active ? "opacity-100" : "opacity-70",
                  )}
                >
                  <ModeIcon className="size-3 shrink-0 mt-[2px]" aria-hidden="true" />
                  <span>
                    <span className={active ? "font-semibold" : "font-medium"}>
                      {CHAT_MODE_LABEL[m]()}
                    </span>
                    <span> — {CHAT_MODE_DESCRIPTION[m]()}</span>
                  </span>
                </li>
              );
            })}
          </ul>
        </TooltipContent>
      </Tooltip>
      <span aria-live="polite" className="sr-only">
        {announce ? label : ""}
      </span>
    </>
  );
}
