"use client";

import * as React from "react";
import { FastForward, Pause, Play, PlayPause } from "@/shared/ui/icons";
import { formatMsg } from "@/shared/lib/messages";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { cn } from "@/shared/lib/utils";

import { CHAT_MODES, CHAT_MODE_DESCRIPTION, CHAT_MODE_HUE, CHAT_MODE_LABEL } from "@/shared/lib/chat-mode";
import type { ChatMode } from "../lib/types";

interface ChatModeControlProps {
  mode: ChatMode;
  onChange: (mode: ChatMode) => void;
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

/** The composer's permission button: a tap moves to the next mode, the tooltip lists all four. */
export function ChatModeControl({ mode, onChange, className }: ChatModeControlProps) {
  const Icon = ICONS[mode];
  const label = CHAT_MODE_LABEL[mode]();
  // A focused button's new name is not read reliably, so a tap also writes
  // the new mode to a live region. It stays empty until the first tap.
  const [announce, setAnnounce] = React.useState(false);

  return (
    <>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={() => {
              setAnnounce(true);
              onChange(
                CHAT_MODES[(CHAT_MODES.indexOf(mode) + 1) % CHAT_MODES.length] ?? "supervised",
              );
            }}
            aria-label={formatMsg("agent.mode.trigger", { mode: label })}
            className={cn(
              "inline-flex size-9 shrink-0 items-center justify-center rounded-lg",
              "min-h-[44px] transition-all duration-150 hover:bg-accent/60 active:scale-[0.97] cursor-pointer md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
              className,
            )}
            style={{ color: CHAT_MODE_HUE[mode] }}
          >
            {/* Only the icon shows; the name is in the aria-label and the tooltip. */}
            <Icon className="size-4" aria-hidden="true" />
          </button>
        </TooltipTrigger>
        <TooltipContent
          side="top"
          className="w-max max-w-[min(20rem,var(--radix-tooltip-content-available-width))] px-2 py-1.5 text-start text-wrap font-normal"
        >
          <ul className="space-y-1">
            {CHAT_MODES.map((m) => {
              const ModeIcon = ICONS[m];
              const active = m === mode;
              return (
                <li
                  key={m}
                  className={cn(
                    "flex items-start gap-1.5 leading-tight",
                    active ? "opacity-100" : "opacity-60",
                  )}
                >
                  <ModeIcon className="size-3 shrink-0 mt-[2px]" aria-hidden="true" />
                  <span>
                    <span className={active ? "font-semibold" : "font-medium"}>
                      {CHAT_MODE_LABEL[m]()}
                    </span>
                    <span className="opacity-80"> — {CHAT_MODE_DESCRIPTION[m]()}</span>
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
