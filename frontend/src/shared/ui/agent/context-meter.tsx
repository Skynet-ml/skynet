"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import {
  CONTEXT_DOTS,
  CONTEXT_FULL_FROM,
  breakdownLines,
  contextUsage,
  dotColor,
  litDots,
  type ContextBreakdown,
} from "./context-usage";

// A 4×4 dot matrix in a 16 px box. It fills row by row from the top start.
// RTL keeps the LTR order: it is a gauge, not reading order.
const CELLS = Array.from({ length: CONTEXT_DOTS }, (_, i) => ({
  x: (i % 4) * 4 + 2,
  y: Math.floor(i / 4) * 4 + 2,
}));

/**
 * A small dot matrix in the composer that shows how full the chat's context window
 * is; its tooltip gives the numbers. It only draws: the caller works out the
 * tokens, so the look can change without the logic.
 */
export function ContextMeter({
  used,
  window,
  breakdown,
}: {
  used: number | null;
  window: number | null;
  /** A local CLI's own counts; the tooltip lists them under the summary, as T3 Code does. */
  breakdown?: ContextBreakdown | null;
}) {
  const u = contextUsage(used, window);
  if (!u) return null;
  const locale = getActiveIntlLocale();
  const count = (n: number) => n.toLocaleString(locale);
  const usd = (n: number) =>
    n.toLocaleString(locale, { style: "currency", currency: "USD", maximumFractionDigits: n < 1 ? 4 : 2 });
  const lines = breakdownLines(breakdown).map((l) => {
    if (l.line === "input") return formatMsg("shared.agent.context_input", { tokens: count(l.tokens) });
    if (l.line === "input_cached")
      return formatMsg("shared.agent.context_input_cached", { tokens: count(l.tokens), cached: count(l.cached) });
    if (l.line === "output") return formatMsg("shared.agent.context_output", { tokens: count(l.tokens) });
    return formatMsg("shared.agent.context_cost", { cost: usd(l.usd) });
  });
  const full = u.usage >= CONTEXT_FULL_FROM;
  const lit = litDots(u.usage);
  const color = dotColor(u.usage);
  return (
    <TooltipButton
      side="top"
      align="center"
      tooltip={
        <span className="flex flex-col gap-0.5 whitespace-nowrap text-center">
          <span className="text-muted-foreground">{msg("shared.agent.context_label")}</span>
          <span className={full ? "text-muted-foreground" : undefined}>
            {formatMsg("shared.agent.context_summary", {
              usage: u.usage,
              used: u.usedK,
              window: u.windowK,
            })}
          </span>
          {lines.map((line) => (
            <span key={line} className="text-muted-foreground tabular-nums" data-testid="context-breakdown">
              {line}
            </span>
          ))}
        </span>
      }
    >
      <span
        role="img"
        tabIndex={0}
        aria-label={formatMsg("shared.agent.context_aria", { percent: u.usage })}
        className="inline-flex size-7 shrink-0 items-center justify-center rounded-full text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <svg viewBox="0 0 16 16" className="size-4" aria-hidden>
          {CELLS.map(({ x, y }, i) => {
            const on = i < lit;
            return (
              <circle
                key={i}
                cx={x}
                cy={y}
                r={1.4}
                fill={on ? color : "currentColor"}
                opacity={on ? 1 : 0.2}
                className="transition-opacity duration-150 ease-out motion-reduce:transition-none"
              />
            );
          })}
        </svg>
      </span>
    </TooltipButton>
  );
}
