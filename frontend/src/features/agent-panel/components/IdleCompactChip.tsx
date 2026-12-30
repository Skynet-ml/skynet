"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowsInLineVertical } from "@/shared/ui/icons";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import type { IdleCompact } from "../hooks/use-idle-compact";
import { compactCount } from "./ChatContextUsage";

/** Beside the context meter of an idle, large chat: whether the next message compacts the chat first. */
export function IdleCompactChip({ offer, tokens }: { offer: IdleCompact; tokens: number }) {
  return (
    <TooltipButton
      tooltip={formatMsg(offer.on ? "agent.idle_compact.on" : "agent.idle_compact.off", {
        tokens: compactCount(tokens),
      })}
    >
      <button
        type="button"
        aria-pressed={offer.on}
        onClick={offer.toggle}
        className="inline-flex h-7 shrink-0 items-center gap-1 rounded-soft px-2 text-xs text-muted-foreground transition-colors duration-150 hover:bg-accent aria-pressed:bg-accent/60 aria-pressed:text-foreground [@media(hover:none)_and_(pointer:coarse)]:h-11"
      >
        <ArrowsInLineVertical aria-hidden className="size-3.5" />
        {msg("agent.idle_compact.label")}
      </button>
    </TooltipButton>
  );
}
