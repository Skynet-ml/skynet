"use client";

import { Gauge } from "@/shared/ui/icons";
import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  BUFFER_ROW,
  COMPACT_FROM,
  FREE_ROW,
  OTHER_ROW,
  TOTAL_ROW,
  barSegments,
  humanizeRowId,
  levelColor,
  toneColor,
  type ContextBreakdown,
  type ContextPanel,
} from "@/shared/ui/agent/context-usage";
import { Button } from "@/shared/ui/primitives/button";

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

// A running reply already shows in the chat, so the disabled button needs no words for it.
const BLOCK_MESSAGE: Partial<Record<CompactBlock, MessageKey>> = {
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
    // The auto-compact line: two significant digits.
    sig2: new Intl.NumberFormat(locale, { notation: "compact", maximumSignificantDigits: 2 }),
    percent: new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }),
    usd: new Intl.NumberFormat(locale, {
      style: "currency",
      currency: "USD",
      maximumFractionDigits: 2,
    }),
    // A row's share of the window: one decimal ("0.4%").
    rowPercent: new Intl.NumberFormat(locale, {
      style: "percent",
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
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

/** Bar segments in order: each one's id, tokens and color. */
type BarSegments = ReadonlyArray<{ id: string; tokens: number; color: string }>;

/** A stacked bar of `segments`, each as wide as its share of their sum, with 1px seams. */
function ContextBar({ segments }: { segments: BarSegments }) {
  if (!segments.some((s) => s.tokens > 0)) return null;
  return (
    // The rows below hold the same numbers for a screen reader.
    <div aria-hidden className="flex h-2 w-full gap-px overflow-hidden rounded-full">
      {segments.map((s) => (
        <span
          key={s.id}
          data-testid="context-segment"
          data-row={s.id}
          className="h-full min-w-px"
          style={{ flexGrow: s.tokens, flexBasis: 0, background: s.color }}
        />
      ))}
    </div>
  );
}

/** One bar line: the label and its total at the two ends, the bar full width below them. */
function ContextLine({
  id,
  label,
  total,
  segments,
}: {
  id: "input" | "output";
  label: string;
  total: string;
  segments: BarSegments;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span
        data-testid={`context-${id}`}
        className="flex items-baseline justify-between gap-3 leading-tight"
      >
        <span className="text-xs text-muted-foreground">{label}</span>
        <span className="font-semibold tabular-nums">
          <bdi>{total}</bdi>
        </span>
      </span>
      <ContextBar segments={segments} />
    </div>
  );
}

/**
 * The context popover's body: the percent, an input bar of the used rows
 * and an output bar, each with its total, the rows (used rows largest first,
 * then the autocompact buffer and free space), the auto-compaction distance
 * and the compact button. It shows `panel` as is, so the ring and the popover agree.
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
  // The bar shows what the used tokens are made of; the header percent gives the window.
  const inputSegments = barSegments(panel.rows)
    .filter((s) => s.id !== BUFFER_ROW && s.id !== FREE_ROW)
    .map((s) => ({ id: s.id, tokens: s.tokens, color: toneColor(s.tone) }));
  const outputTokens = breakdown?.outputTokens ?? null;
  const cachedTokens = breakdown?.cachedInputTokens || null;
  const costUsd = breakdown?.costUsd ?? null;
  const showCompact = compact && panel.percent != null && panel.percent >= COMPACT_FROM;
  const blocked = compact?.compacting ? null : (compact?.blocked ?? null);
  return (
    <div className="flex w-72 flex-col gap-3 p-3 text-sm" data-testid="context-popover">
      <div className="flex flex-col gap-0.5">
        <div className="flex items-baseline justify-between gap-3">
          <span className="flex items-center gap-1.5 font-medium text-foreground">
            <Gauge aria-hidden className="size-4 text-muted-foreground" />
            {msg("shared.agent.context_label")}
          </span>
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
        {panel.over > 0 && (
          <span data-testid="context-over" className="text-destructive tabular-nums">
            {withIsolatedValues("agent.context.over", { over: f.compact.format(panel.over) })}
          </span>
        )}
      </div>

      <div className="flex flex-col gap-3">
        <ContextLine
          id="input"
          label={msg("agent.context.input")}
          total={f.compact.format(panel.used)}
          segments={inputSegments}
        />
        {outputTokens != null && (
          <ContextLine
            id="output"
            label={msg("agent.context.output")}
            total={f.compact.format(outputTokens)}
            segments={[{ id: "output", tokens: outputTokens, color: "var(--mode-supervised)" }]}
          />
        )}
      </div>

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

      {(cachedTokens != null || costUsd != null) && (
        <dl className="flex flex-col gap-1 border-t border-border/60 pt-2">
          {cachedTokens != null && (
            <div data-testid="context-cached" className="flex items-center justify-between gap-2">
              <dt className="text-muted-foreground">{msg("agent.context.cached")}</dt>
              <dd className="tabular-nums">
                <bdi>{f.compact.format(cachedTokens)}</bdi>
              </dd>
            </div>
          )}
          {costUsd != null && (
            <div data-testid="context-cost" className="flex items-center justify-between gap-2">
              <dt className="text-muted-foreground">{msg("agent.context.cost")}</dt>
              <dd className="tabular-nums">
                <bdi>
                  {costUsd > 0 && costUsd < 0.01
                    ? `< ${f.usd.format(0.01)}`
                    : f.usd.format(costUsd)}
                </bdi>
              </dd>
            </div>
          )}
        </dl>
      )}

      {panel.autoCompact && (
        <p data-testid="context-autocompact" className="text-center text-muted-foreground">
          {panel.autoCompact.soon
            ? msg("agent.context.compacts_soon")
            : withIsolatedValues("agent.context.until_compact", {
                tokens: f.sig2.format(panel.autoCompact.tokens),
              })}
        </p>
      )}

      {(showCompact || compact?.lastCompactedAt) && (
        <div className="flex flex-col gap-1.5 border-t border-border/60 pt-2">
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
          {showCompact && blocked && BLOCK_MESSAGE[blocked] && (
            <p data-testid="context-compact-blocked" className="text-xs text-muted-foreground">
              {msg(BLOCK_MESSAGE[blocked]!)}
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
