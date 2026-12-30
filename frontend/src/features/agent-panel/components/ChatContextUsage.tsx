"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ContextMeter } from "@/shared/ui/agent/context-meter";
import { contextPanel, type ContextReport } from "@/shared/ui/agent/context-usage";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { TooltipBody } from "@/shared/ui/tooltip-button";

import { ChatContextPopover, type ContextCompactControls } from "./ChatContextPopover";

/**
 * The composer's context square. It shows the chat's latest `context_usage`
 * report: the route's exact total against the route's own window. A click
 * opens the context popover with the same numbers. A report without a total
 * gives an empty ring, and the popover shows the counts it has. Without a
 * report the square renders nothing.
 */
export function ChatContextUsage({
  usage,
  compact = null,
}: {
  usage: ContextReport | null;
  compact?: ContextCompactControls | null;
}) {
  const [open, setOpen] = React.useState(false);
  const panel = React.useMemo(() => contextPanel(usage), [usage]);
  // With no report (another chat, or a reset) the popover closes, so it does not reopen by itself later.
  if (!usage && open) setOpen(false);
  if (!usage) return null;
  const percent = panel?.percent ?? null;
  const label =
    panel == null
      ? msg("shared.agent.context_label")
      : percent == null
        ? formatMsg("agent.context.aria_tokens", {
            tokens: panel.used.toLocaleString(getActiveIntlLocale()),
          })
        : formatMsg("shared.agent.context_aria", { percent });
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip open={open ? false : undefined}>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <ContextMeter percent={percent} level={panel?.level ?? "normal"} aria-label={label} />
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent side="top">
          <TooltipBody
            centered
            title={
              panel?.window == null
                ? label
                : formatMsg("agent.context.tooltip_used", {
                    used: compactCount(panel.used),
                    window: compactCount(panel.window),
                  })
            }
            detail={
              percent == null
                ? null
                : formatMsg("agent.context.tooltip_left", { percent: 100 - percent })
            }
          />
        </TooltipContent>
      </Tooltip>
      <PopoverContent
        side="top"
        align="end"
        className="w-auto p-0"
        aria-label={msg("shared.agent.context_label")}
      >
        <ChatContextPopover
          panel={panel}
          breakdown={usage}
          compact={
            compact && {
              ...compact,
              onCompact: () => {
                setOpen(false);
                compact.onCompact();
              },
            }
          }
        />
      </PopoverContent>
    </Popover>
  );
}

/** A token count in the viewer's locale, compact ("84.4K"). */
export function compactCount(tokens: number): string {
  return new Intl.NumberFormat(getActiveIntlLocale(), {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(tokens);
}
