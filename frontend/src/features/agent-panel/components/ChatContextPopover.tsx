"use client";

import { CaretDown, Gauge } from "@/shared/ui/icons";
import * as React from "react";

import { baseName } from "@/shared/lib/file-links";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  BUFFER_ROW,
  COMPACT_FROM,
  FREE_ROW,
  OTHER_ROW,
  barSegments,
  groupContextItems,
  humanizeRowId,
  levelColor,
  toneColor,
  type ContextBreakdown,
  type ContextItem,
  type ContextPanel,
  type ContextPanelRow,
} from "@/shared/ui/agent/context-usage";
import { cnGrid } from "@/shared/ui/disclosure";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { HoverTooltip } from "@/shared/ui/tooltip-button";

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
  [BUFFER_ROW]: "agent.context.row.autocompact_buffer",
  [FREE_ROW]: "agent.context.row.free_space",
  [OTHER_ROW]: "agent.context.row.other",
};

/** A row's label: the catalog's words for a known id, else the id as words. */
export function contextRowLabel(id: string): string {
  const key = Object.hasOwn(ROW_LABELS, id) ? ROW_LABELS[id] : undefined;
  return key ? msg(key) : humanizeRowId(id);
}

/** The Messages row's items are kinds of messages, not names. */
const MESSAGE_KINDS: Record<string, MessageKey> = {
  user: "agent.context.item.user",
  assistant: "agent.context.item.assistant",
  tool_results: "agent.context.item.tool_results",
  attachments: "agent.context.item.attachments",
};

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

type Formats = ReturnType<typeof formats>;

/** The number columns. Numbers read left to right in Hebrew too, so their digits line up on the right. */
const TOKENS_COLUMN = "w-14 shrink-0 text-right tabular-nums";
const PERCENT_COLUMN = "w-12 shrink-0 text-right tabular-nums text-muted-foreground";

/** The window as one stacked bar with 1px seams: the used rows, then the buffer and free space. */
function ContextBar({ rows }: { rows: readonly ContextPanelRow[] }) {
  if (rows.length === 0) return null;
  return (
    // The rows below hold the same numbers for a screen reader.
    <div aria-hidden className="flex h-2 w-full gap-px overflow-hidden rounded-full">
      {barSegments(rows).map((s) => (
        <span
          key={s.id}
          data-testid="context-segment"
          data-row={s.id}
          className="h-full min-w-px"
          style={{ flexGrow: s.tokens, flexBasis: 0, background: toneColor(s.tone) }}
        />
      ))}
    </div>
  );
}

/**
 * A file's path on one line. The folders give way first, so the file name
 * stays in view; the full path shows on hover and focus. A touch screen has
 * no hover, so there the path wraps.
 *
 * The path is a tab stop only while its list is `open`: the popover's focus
 * loop counts tab stops by `tabIndex` and does not know `inert`.
 */
function ItemPath({ path, open }: { path: string; open: boolean }) {
  const cut = path.length - baseName(path).length - 1;
  if (cut < 0) return <bdi className="min-w-0 truncate">{path}</bdi>;
  return (
    <HoverTooltip
      side="top"
      label={
        <span dir="ltr" className="[overflow-wrap:anywhere]">
          {path}
        </span>
      }
    >
      <span
        dir="ltr"
        tabIndex={open ? 0 : undefined}
        data-testid="context-path"
        className="flex min-w-0 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring any-pointer-coarse:flex-wrap"
      >
        <span className="min-w-0 truncate text-muted-foreground any-pointer-coarse:whitespace-normal any-pointer-coarse:[overflow-wrap:anywhere]">
          {path.slice(0, cut)}
        </span>
        <span className="max-w-full shrink-0 truncate">{path.slice(cut)}</span>
      </span>
    </HoverTooltip>
  );
}

/** An item's name: a path, a kind of message, "Other" for the unnamed rest, or the name itself. */
function ItemName({ rowId, name, open }: { rowId: string; name: string; open: boolean }) {
  if (!name) return <span>{msg("agent.context.row.other")}</span>;
  if (rowId === "memory_files") return <ItemPath path={name} open={open} />;
  if (rowId === "messages" && Object.hasOwn(MESSAGE_KINDS, name))
    return <span>{msg(MESSAGE_KINDS[name]!)}</span>;
  return <bdi className="min-w-0 [overflow-wrap:anywhere]">{name}</bdi>;
}

/** One line inside an open row; its number sits in the row's token column. */
function DetailLine({
  tokens,
  hasPercent,
  className,
  children,
}: {
  tokens: string | null;
  hasPercent: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={cn("flex items-baseline gap-2 py-0.5", className)}>
      <span className="flex min-w-0 flex-1">{children}</span>
      {tokens != null && (
        <span className={TOKENS_COLUMN}>
          <bdi>{tokens}</bdi>
        </span>
      )}
      {hasPercent && <span aria-hidden className="w-12 shrink-0" />}
    </div>
  );
}

/** What a row holds, by connector when the tools name one. */
function RowDetails({ row, open, f }: { row: ContextPanelRow; open: boolean; f: Formats }) {
  const hasPercent = row.percent != null;
  const lines = (items: readonly ContextItem[]) =>
    items.map((item, i) => (
      <li key={i} data-testid="context-item">
        <DetailLine tokens={f.compact.format(item.tokens)} hasPercent={hasPercent}>
          <ItemName rowId={row.id} name={item.name} open={open} />
        </DetailLine>
      </li>
    ));
  return (
    <ul className="pb-1.5 ps-4 text-xs">
      {groupContextItems(row.items).map(({ source, tokens, items }) =>
        source == null ? (
          <React.Fragment key="">{lines(items)}</React.Fragment>
        ) : (
          <li key={source} data-testid="context-source">
            <DetailLine
              tokens={tokens == null ? null : f.compact.format(tokens)}
              hasPercent={hasPercent}
              className="font-medium"
            >
              <bdi className="min-w-0 [overflow-wrap:anywhere]">{source}</bdi>
            </DetailLine>
            <ul className="ps-3">{lines(items)}</ul>
          </li>
        ),
      )}
    </ul>
  );
}

/** One row of the split. A row that lists what it holds is a button that opens the list. */
function ContextRow({ row, f }: { row: ContextPanelRow; f: Formats }) {
  const [open, setOpen] = React.useState(false);
  const detailsId = React.useId();
  // The buffer and free space hold nothing, so they stay in the background.
  const quiet = row.id === BUFFER_ROW || row.id === FREE_ROW;
  const line = (
    <>
      <span
        aria-hidden
        className="size-2 shrink-0 rounded-[2px]"
        style={{ background: toneColor(row.tone) }}
      />
      <span className="flex min-w-0 flex-1 items-center gap-1">
        <span className="truncate">{contextRowLabel(row.id)}</span>
        {row.items.length > 0 && (
          <CaretDown
            aria-hidden
            className={cn(
              "size-3 shrink-0 text-muted-foreground transition-transform duration-200 motion-reduce:transition-none",
              open && "rotate-180",
            )}
          />
        )}
      </span>
      <span className={TOKENS_COLUMN}>
        <bdi>{f.compact.format(row.tokens)}</bdi>
      </span>
      {row.percent != null && (
        <span className={PERCENT_COLUMN}>
          <bdi>{f.rowPercent.format(row.percent / 100)}</bdi>
        </span>
      )}
    </>
  );
  const lineClass = cn(
    "flex w-full items-center gap-2 py-1 text-start",
    quiet ? "text-xs text-muted-foreground" : "any-pointer-coarse:min-h-10",
  );
  return (
    <li data-testid="context-row" data-row={row.id}>
      {row.items.length === 0 ? (
        <div className={lineClass}>{line}</div>
      ) : (
        <>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={detailsId}
            onClick={() => setOpen(!open)}
            className={cn(
              lineClass,
              "-mx-1.5 w-[calc(100%+0.75rem)] cursor-pointer rounded-md px-1.5 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring",
            )}
          >
            {line}
          </button>
          <div
            id={detailsId}
            className={cn(cnGrid(open), "motion-reduce:transition-none")}
            inert={open ? undefined : true}
          >
            <div className="min-w-0 overflow-hidden">
              <RowDetails row={row} open={open} f={f} />
            </div>
          </div>
        </>
      )}
    </li>
  );
}

/** A count beside the split, such as the cached input: a label and its value. */
type CountLine = { id: string; label: string; value: string };

/**
 * The context popover's body: the total and percent, the bar, the rows with
 * what they hold, the other counts, the auto-compaction distance and the
 * compact button. It shows `panel` as is, so the ring and the popover agree.
 * A route without a split shows its counts only. `panel` is null when the
 * route reports no total.
 */
export function ChatContextPopover({
  panel,
  breakdown,
  compact,
}: {
  panel: ContextPanel | null;
  breakdown?: ContextBreakdown | null;
  compact?: ContextCompactControls | null;
}) {
  const f = formats();
  const split = panel != null && !panel.totalOnly;
  const tokenLine = (id: string, label: MessageKey, tokens: number | null | undefined) =>
    tokens == null ? [] : [{ id, label: msg(label), value: f.compact.format(tokens) }];
  const input = tokenLine("input", "agent.context.input", breakdown?.inputTokens);
  const cached = tokenLine("cached", "agent.context.cached", breakdown?.cachedInputTokens || null);
  const output = tokenLine("output", "agent.context.output", breakdown?.outputTokens);
  const costUsd = breakdown?.costUsd ?? null;
  const cost =
    costUsd == null
      ? []
      : [
          {
            id: "cost",
            label: msg("agent.context.cost"),
            value:
              costUsd > 0 && costUsd < 0.01 ? `< ${f.usd.format(0.01)}` : f.usd.format(costUsd),
          },
        ];
  // With a split, the header total is the input, so only the other counts follow the rows.
  const counts: CountLine[] = split
    ? [...cached, ...output, ...cost]
    : [...input, ...cached, ...output];
  const percent = panel?.percent ?? null;
  const showCompact = compact && percent != null && percent >= COMPACT_FROM;
  const blocked = compact?.compacting ? null : (compact?.blocked ?? null);
  return (
    <div
      className="flex w-[min(22rem,calc(100vw-1rem))] flex-col gap-3 p-3 text-sm"
      data-testid="context-popover"
    >
      <div className="flex flex-col gap-0.5">
        <div className="flex items-center justify-between gap-3">
          <span className="flex min-w-0 items-center gap-1.5 font-medium text-foreground">
            <Gauge aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            <span className="truncate">{msg("shared.agent.context_label")}</span>
            {panel?.estimated && (
              <Badge variant="meta" size="sm" data-testid="context-estimated">
                {msg("agent.context.estimated")}
              </Badge>
            )}
          </span>
          {panel != null && percent != null && (
            <span
              data-testid="context-percent"
              className="text-base font-semibold tabular-nums"
              style={panel.level === "normal" ? undefined : { color: levelColor(panel.level) }}
            >
              <bdi>{f.percent.format(percent / 100)}</bdi>
            </span>
          )}
        </div>
        {panel != null && (
          <span data-testid="context-total" className="text-xs text-muted-foreground tabular-nums">
            {panel.window == null
              ? withIsolatedValues("agent.session.context_tokens", {
                  tokens: f.compact.format(panel.used),
                })
              : withIsolatedValues("agent.context.tooltip_used", {
                  used: f.compact.format(panel.used),
                  window: f.compact.format(panel.window),
                })}
          </span>
        )}
        {panel != null && panel.over > 0 && (
          <span data-testid="context-over" className="text-xs text-destructive tabular-nums">
            {withIsolatedValues("agent.context.over", { over: f.compact.format(panel.over) })}
          </span>
        )}
      </div>

      {panel == null && counts.length === 0 && (
        <p data-testid="context-empty" className="text-muted-foreground">
          {msg("agent.context.empty")}
        </p>
      )}

      {/* A lone total with no window would fill the bar and say nothing. */}
      {panel != null && (split || panel.window != null) && <ContextBar rows={panel.rows} />}

      {split && (
        <ul className="flex flex-col">
          {panel.rows.map((row) => (
            <ContextRow key={row.id} row={row} f={f} />
          ))}
        </ul>
      )}

      {counts.length > 0 && (
        <dl
          className={cn("flex flex-col gap-1", split && "border-t border-border/60 pt-2 text-xs")}
        >
          {counts.map(({ id, label, value }) => (
            <div
              key={id}
              data-testid={`context-${id}`}
              className="flex items-center justify-between gap-2"
            >
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="min-w-12 text-right tabular-nums">
                <bdi>{value}</bdi>
              </dd>
            </div>
          ))}
        </dl>
      )}

      {panel?.autoCompact && (
        <p data-testid="context-autocompact" className="text-center text-xs text-muted-foreground">
          {withIsolatedValues("agent.context.until_compact", {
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
