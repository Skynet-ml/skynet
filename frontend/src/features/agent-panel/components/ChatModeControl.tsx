"use client";

import * as React from "react";
import { Check, Lock, PencilSimpleLine, ShieldCheck, ShieldSlash } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { cn } from "@/shared/lib/utils";

import { CHAT_MODES, CHAT_MODE_DESCRIPTION, CHAT_MODE_HUE, CHAT_MODE_LABEL } from "@/shared/lib/chat-mode";
import type { ChatMode } from "../lib/types";

interface ChatModeControlProps {
  mode: ChatMode;
  onChange: (mode: ChatMode) => void;
  className?: string;
}

// T3 Code's icons: a lock asks first, a pen accepts edits, a shield lets the
// provider approve routine actions, and full access drops every prompt.
const ICONS: Record<ChatMode, React.ComponentType<{ className?: string }>> = {
  supervised: Lock,
  auto_accept_edits: PencilSimpleLine,
  auto: ShieldCheck,
  full_access: ShieldSlash,
};

/** The composer's permission control: a chip that opens the four modes, as in T3 Code. */
export function ChatModeControl({ mode, onChange, className }: ChatModeControlProps) {
  const Icon = ICONS[mode];
  const label = CHAT_MODE_LABEL[mode]();
  // A focused trigger's new name is not read reliably, so a pick also writes
  // the new mode to a live region. It stays empty until the first pick.
  const [announce, setAnnounce] = React.useState(false);

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label={formatMsg("agent.mode.trigger", { mode: label })}
            title={formatMsg("agent.mode.tooltip", {
              trigger: formatMsg("agent.mode.trigger", { mode: label }),
              description: CHAT_MODE_DESCRIPTION[mode](),
            })}
            className={cn(
              "inline-flex size-9 shrink-0 items-center justify-center rounded-lg",
              "min-h-[44px] transition-all duration-150 hover:bg-accent/60 active:scale-[0.97] cursor-pointer md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
              className,
            )}
            style={{ color: CHAT_MODE_HUE[mode] }}
          >
            {/* Only the icon shows; the name is in the aria-label and the menu. */}
            <Icon className="size-4" aria-hidden="true" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="w-72">
          <DropdownMenuLabel>{msg("agent.mode.menu_title")}</DropdownMenuLabel>
          {CHAT_MODES.map((m) => {
            const ModeIcon = ICONS[m];
            const active = m === mode;
            return (
              <DropdownMenuItem
                key={m}
                role="menuitemradio"
                aria-checked={active}
                className="items-start"
                onSelect={() => {
                  setAnnounce(true);
                  if (!active) onChange(m);
                }}
              >
                <ModeIcon className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className={active ? "font-semibold" : "font-medium"}>
                    {CHAT_MODE_LABEL[m]()}
                  </span>
                  <span className="text-xs text-muted-foreground">{CHAT_MODE_DESCRIPTION[m]()}</span>
                </span>
                {active && <Check className="mt-0.5 size-4 shrink-0" aria-hidden="true" />}
              </DropdownMenuItem>
            );
          })}
        </DropdownMenuContent>
      </DropdownMenu>
      <span aria-live="polite" className="sr-only">
        {announce ? label : ""}
      </span>
    </>
  );
}
