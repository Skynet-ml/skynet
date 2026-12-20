"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  BUFFER_ROW,
  COMPACT_FROM,
  FREE_ROW,
  OTHER_ROW,
  TOTAL_ROW,
  barSegments,
  breakdownLines,
  humanizeRowId,
  levelColor,
  toneColor,
  type ContextBreakdown,
  type ContextPanel,
  type ContextPanelRow,
} from "@/shared/ui/agent/context-usage";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** Why the compact button is off: a running turn, a request that waits for an answer, or unsent files. */
export type CompactBlock = "turn" | "answer" | "files";

/** The popover's compact controls; the panel gives the button only from `COMPACT_FROM` percent. */
export interface ContextCompactControls {
  onCompact: () => void;
  blocked: CompactBlock | null;
  /** A compaction runs now. */
  compacting: boolean;
  /** When the chat's latest compaction ran, or null. */
  lastCompactedAt: string | null;
}

const BLOCK_MESSAGE: Record<CompactBlock, MessageKey> = {
  turn: "agent.context.compact_wait_turn",
  answer: "agent.context.compact_wait_answer",
  files: "agent.context.compact_wait_files",
};

const ROW_LABELS: Record<string, MessageKey> = {
  system_prompt: "agent.context.row.system_prompt",
  builtin_tools: "agent.context.row.builtin_tools",
  connector_tools: "agent.context.row.connector_tools",
  connector_instructions: "agent.context.row.connector_instructions",
  skills: "agent.context.row.skills",
  memory_files: "agent.context.row.memory_files",
  custom_agents: "agent.context.row.custom_agents",
  messages: "agent.context.row.messages",
  [TOTAL_ROW]: "agent.context.row.cli_context",
  [BUFFER_ROW]: "agent.context.row.autocompact_buffer",
  [FREE_ROW]: "agent.context.row.free_space",
  [OTHER_ROW]: "agent.context.row.other",
};

/** A row's label: the catalog's words for a known id, else the id as words. */
export function contextRowLabel(id: string): string {
  const key = Object.hasOwn(ROW_LABELS, id) ? ROW_LABELS[id] : undefined;
  return key ? msg(key) : humanizeRowId(id);
}

/** The number formats of the popover, in the viewer's locale. */
function formats() {
  const locale = getActiveIntlLocale();
  return {
    // Header and rows: compact, at most one decimal ("84.4K").
    compact: new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 }),
    // The bar's tooltips and the auto-compact line: two significant digits.
    sig2: new Intl.NumberFormat(locale, { notation: "compact", maximumSignificantDigits: 2 }),
    percent: new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }),
    // A row's share of the window: one decimal ("0.4%").
    rowPercent: new Intl.NumberFormat(locale, {
      style: "percent",
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    }),
    // A bar segment's share: two significant digits.
    sig2Percent: new Intl.NumberFormat(locale, { style: "percent", maximumSignificantDigits: 2 }),
    count: new Intl.NumberFormat(locale),
    usd: (n: number) =>
      n.toLocaleString(locale, {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: n < 1 ? 4 : 2,
      }),
  };
}

/**
 * The message `key` with each value in its own `<bdi>`. Only the numbers are
 * isolated, so the words keep the page's direction in Hebrew.
 */
function withIsolatedValues(key: MessageKey, values: Record<string, string>): React.ReactNode[] {
  const marks = Object.fromEntries(
    Object.keys(values).map((name) => [name, `\u0000${name}\u0000`]),
  );
  return formatMsg(key, marks)
    .split("\u0000")
    .map((part, i) =>
      i % 2 === 1 && Object.hasOwn(values, part) ? <bdi key={i}>{values[part]}</bdi> : part,
    );
}

/** The stacked bar: one segment per row, 1px seams, a tooltip on each segment. */
function ContextBar({
  rows,
  f,
}: {
  rows: readonly ContextPanelRow[];
  f: ReturnType<typeof formats>;
}) {
  const segments = barSegments(rows);
  const total = segments.reduce((sum, s) => sum + s.tokens, 0);
  if (!total) return null;
  return (
    // The rows below hold the same numbers for a screen reader.
    <div aria-hidden className="flex h-2 w-full gap-px overflow-hidden rounded-full">
      {segments.map((s) => {
        const label = contextRowLabel(s.id);
        const amount = f.sig2.format(s.tokens);
        const tip =
          s.share == null
            ? formatMsg("agent.context.segment_tokens", { label, amount })
            : formatMsg("agent.context.segment", {
                label,
                amount,
                share: f.sig2Percent.format(s.share),
              });
        return (
          <TooltipButton key={s.id} tooltip={tip} side="top">
            <span
              data-testid="context-segment"
              data-row={s.id}
              className="h-full min-w-px"
              style={{ flexGrow: s.tokens, flexBasis: 0, background: toneColor(s.tone) }}
            />
          </TooltipButton>
        );
      })}
    </div>
  );
}

/**
 * The context popover's body: the total against the window, a stacked bar,
 * the rows (used rows largest first, then the autocompact buffer and free
 * space), the auto-compaction distance, the token counts, and the compact
 * button. It shows `panel` as is, so the ring and the popover agree.
 */
export function ChatContextPopover({
  panel,
  breakdown,
  compact,
}: {
  panel: ContextPanel;
  breakdown?: ContextBreakdown | null;
  compact?: ContextCompactControls | null;
}) {
  const f = formats();
  const used = f.compact.format(panel.used);
  const lines = breakdownLines(breakdown).map((l) => {
    if (l.line === "input")
      return formatMsg("shared.agent.context_input", { tokens: f.count.format(l.tokens) });
    if (l.line === "input_cached")
      return formatMsg("shared.agent.context_input_cached", {
        tokens: f.count.format(l.tokens),
        cached: f.count.format(l.cached),
      });
    if (l.line === "output")
      return formatMsg("shared.agent.context_output", { tokens: f.count.format(l.tokens) });
    return formatMsg("shared.agent.context_cost", { cost: f.usd(l.usd) });
  });
  const showCompact = compact && panel.percent != null && panel.percent >= COMPACT_FROM;
  const blocked = compact?.compacting ? null : (compact?.blocked ?? null);
  return (
    <div className="flex w-72 flex-col gap-3 p-3 text-sm" data-testid="context-popover">
      <div className="flex flex-col gap-0.5">
        <div className="flex items-baseline justify-between gap-3">
          <span className="font-medium text-foreground">{msg("shared.agent.context_label")}</span>
          {panel.percent != null && (
            <span
              data-testid="context-percent"
              className="tabular-nums font-medium"
              style={panel.level === "normal" ? undefined : { color: levelColor(panel.level) }}
            >
              <bdi>{f.percent.format(panel.percent / 100)}</bdi>
            </span>
          )}
        </div>
        <span data-testid="context-total" className="text-muted-foreground tabular-nums">
          {panel.window == null
            ? withIsolatedValues("agent.context.used_only", { used })
            : withIsolatedValues("agent.context.used_of", {
                used,
                window: f.compact.format(panel.window),
              })}
        </span>
        {panel.over > 0 && (
          <span data-testid="context-over" className="text-destructive tabular-nums">
            {withIsolatedValues("agent.context.over", { over: f.compact.format(panel.over) })}
          </span>
        )}
      </div>

      <ContextBar rows={panel.rows} f={f} />

      <ul className="flex flex-col gap-1">
        {panel.rows.map((row) => (
          <li
            key={row.id}
            data-testid="context-row"
            data-row={row.id}
            className="flex items-center gap-2"
          >
            <span
              aria-hidden
              className="size-2 shrink-0 rounded-[2px]"
              style={{ background: toneColor(row.tone) }}
            />
            <span className="min-w-0 flex-1 truncate text-muted-foreground">
              {contextRowLabel(row.id)}
            </span>
            <span className="tabular-nums">
              <bdi>{f.compact.format(row.tokens)}</bdi>
            </span>
            {row.percent != null && (
              <span className="w-14 text-end tabular-nums text-muted-foreground">
                <bdi>{f.rowPercent.format(row.percent / 100)}</bdi>
              </span>
            )}
          </li>
        ))}
      </ul>

      {panel.autoCompact && (
        <p data-testid="context-autocompact" className="text-muted-foreground">
          {panel.autoCompact.soon
            ? msg("agent.context.compacts_soon")
            : withIsolatedValues("agent.context.until_compact", {
                tokens: f.sig2.format(panel.autoCompact.tokens),
              })}
        </p>
      )}

      {lines.length > 0 && (
        <div className="flex flex-col gap-0.5 border-t border-border/60 pt-2 text-xs text-muted-foreground tabular-nums">
          {lines.map((line) => (
            <span key={line} data-testid="context-breakdown">
              {line}
            </span>
          ))}
        </div>
      )}

      {(showCompact || compact?.lastCompactedAt) && (
        <div
          className={cn(
            "flex flex-col gap-1.5",
            lines.length === 0 && "border-t border-border/60 pt-2",
          )}
        >
          {showCompact && (
            <Button
              size="sm"
              variant="outline"
              disabled={Boolean(blocked) || compact.compacting}
              onClick={compact.onCompact}
              data-testid="context-compact"
            >
              {compact.compacting ? msg("agent.compact.condensing") : msg("agent.context.compact")}
            </Button>
          )}
          {showCompact && blocked && (
            <p data-testid="context-compact-blocked" className="text-xs text-muted-foreground">
              {msg(BLOCK_MESSAGE[blocked])}
            </p>
          )}
          {compact?.lastCompactedAt && (
            <p data-testid="context-compacted" className="text-xs text-muted-foreground">
              {formatMsg("agent.context.compacted", {
                time: formatRelativeTime(compact.lastCompactedAt),
              })}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
