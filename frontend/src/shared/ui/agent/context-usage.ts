/** How full a chat's context window is, in the numbers the composer's context meter shows. */

/** The meter's dots: a 4×4 grid. */
export const CONTEXT_DOTS = 16;

/** How many of the meter's dots are lit at `usage` percent. */
export function litDots(usage: number): number {
  return Math.round((usage / 100) * CONTEXT_DOTS);
}

/** A local CLI's reported token and cost counts, for the meter's tooltip. */
export interface ContextBreakdown {
  inputTokens: number | null;
  cachedInputTokens: number | null;
  outputTokens: number | null;
  costUsd: number | null;
}

/** One thing inside a row: a file, a skill, a tool or an agent. */
export interface ContextItem {
  /** A file's path, or a name. Empty for the sum of the items that the list leaves out. */
  name: string;
  tokens: number;
  /** The connector a tool comes from. */
  source?: string;
}

/** How the route got its numbers. Only "estimate" is not a real count. */
export type ContextCountMethod = "vendor" | "tokenizer" | "estimate" | "cli";

/** One context row as the backend reports it: a category id, its tokens and what it holds. */
export interface ContextRowReport {
  id: string;
  tokens: number;
  /** Largest first. Absent on older events and on rows with nothing to list. */
  items?: readonly ContextItem[];
}

/**
 * A chat turn's `context_usage` report: the exact total, the window, the
 * auto-compaction threshold and the Claude Code rows. A route without a split
 * sends no rows; a count the route did not report is null or absent.
 */
export interface ContextReport extends ContextBreakdown {
  usedTokens: number | null;
  contextWindow: number | null;
  autoCompactThreshold?: number | null;
  bufferTokens?: number | null;
  rows?: readonly ContextRowReport[];
  countMethod?: ContextCountMethod;
}

/** The Claude Code rows, in the order that fixes each row's color. */
export const CONTEXT_ROW_IDS = [
  "system_prompt",
  "builtin_tools",
  "connector_tools",
  "connector_instructions",
  "skills",
  "memory_files",
  "messages",
  "custom_agents",
] as const;

/** The one row of a route that reports only a total. */
export const TOTAL_ROW = "cli_context";
export const BUFFER_ROW = "autocompact_buffer";
export const FREE_ROW = "free_space";
export const OTHER_ROW = "other";

export const WARNING_FROM = 75;
export const CRITICAL_FROM = 90;
/** The popover offers a manual compaction from this percent. */
export const COMPACT_FROM = 50;
/** Within this many tokens of the threshold, the popover hides the auto-compact line. */
export const COMPACT_SOON_TOKENS = 30_000;
/** The stacked bar's most segments; more rows fold into one "Other" segment. */
export const MAX_SEGMENTS = 6;
/** Categorical colors before the rows turn muted. */
export const CATEGORY_COLORS = 8;

/** A row's color: one of the categorical colors, muted, or the free-space tint. */
export type ContextTone = { category: number } | "muted" | "other" | "free";

export interface ContextPanelRow {
  id: string;
  tokens: number;
  /** Tokens over the window, 0 to 1 or more; null when the window is unknown. */
  share: number | null;
  /** `share` as a percent, rounded to one decimal for each row. Null without a window. */
  percent: number | null;
  tone: ContextTone;
  /** What the row holds, largest first; empty when the route lists nothing. */
  items: readonly ContextItem[];
}

export type ContextLevel = "normal" | "warning" | "critical";

/** Everything the context ring and popover show, worked out from one report. */
export interface ContextPanel {
  /** The reported total, or the rows' sum when the rows add up to more. */
  used: number;
  window: number | null;
  /** Whole percent, at most 100; null when the window is unknown. */
  percent: number | null;
  level: ContextLevel;
  /** Tokens over the window; 0 when within it or when the window is unknown. */
  over: number;
  /** Used rows largest first, then the autocompact buffer, then free space. */
  rows: ContextPanelRow[];
  /** The route reports no split, so `rows` holds only the total beside the buffer and free space. */
  totalOnly: boolean;
  /** The numbers are an estimate, not a count. */
  estimated: boolean;
  /** Null without a known threshold, or within COMPACT_SOON_TOKENS of it. */
  autoCompact: { tokens: number } | null;
}

/** A finite count of zero or more, else null. */
function tokenCount(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

/** The warning level at `percent`. */
export function contextLevel(percent: number | null): ContextLevel {
  if (percent == null) return "normal";
  if (percent >= CRITICAL_FROM) return "critical";
  if (percent >= WARNING_FROM) return "warning";
  return "normal";
}

/** The color of the ring's lit dots and of the popover's percent at `level`. */
export function levelColor(level: ContextLevel): string {
  if (level === "critical") return "var(--destructive)";
  if (level === "warning") return "var(--warning)";
  return "var(--primary)";
}

/**
 * The context panel for one report, or null without a total. Row tokens that
 * the split does not cover (the total minus the rows) go to Messages. When the
 * rows add up to more than the total, their sum is the used total, so the rows,
 * buffer and free space fill the window exactly. The buffer and free space
 * need a window; rows with 0 tokens drop out.
 */
export function contextPanel(report: ContextReport | null | undefined): ContextPanel | null {
  const reportedUsed = tokenCount(report?.usedTokens);
  if (!report || reportedUsed == null) return null;
  const rawWindow = tokenCount(report.contextWindow);
  const window = rawWindow && rawWindow > 0 ? rawWindow : null;

  const split = new Map<string, number>();
  const items = new Map<string, readonly ContextItem[]>();
  for (const row of report.rows ?? []) {
    const tokens = tokenCount(row?.tokens);
    if (typeof row?.id !== "string" || !row.id || tokens == null) continue;
    split.set(row.id, (split.get(row.id) ?? 0) + tokens);
    if (row.items?.length) items.set(row.id, [...(items.get(row.id) ?? []), ...row.items]);
  }
  const totalOnly = split.size === 0;
  if (totalOnly) split.set(TOTAL_ROW, reportedUsed);
  else {
    const rest = reportedUsed - [...split.values()].reduce((a, b) => a + b, 0);
    if (rest > 0) split.set("messages", (split.get("messages") ?? 0) + rest);
  }
  const used = Math.max(reportedUsed, [...split.values()].reduce((a, b) => a + b, 0));

  // A known row keeps its color whatever its size; unknown rows take the next free colors.
  let nextColor = CONTEXT_ROW_IDS.length;
  const toneOf = (id: string): ContextTone => {
    const known = (CONTEXT_ROW_IDS as readonly string[]).indexOf(id);
    const index = id === TOTAL_ROW ? CONTEXT_ROW_IDS.indexOf("messages") : known >= 0 ? known : nextColor++;
    return index < CATEGORY_COLORS ? { category: index } : "muted";
  };
  const share = (tokens: number) => (window ? tokens / window : null);
  const rows: ContextPanelRow[] = [...split]
    .filter(([, tokens]) => tokens > 0)
    .map(([id, tokens]) => ({
      id,
      tokens,
      share: share(tokens),
      percent: null,
      tone: toneOf(id),
      items: items.get(id) ?? [],
    }))
    .sort((a, b) => b.tokens - a.tokens);

  const threshold =
    tokenCount(report.autoCompactThreshold) ??
    (window && tokenCount(report.bufferTokens) != null ? window - (report.bufferTokens as number) : null);
  if (window) {
    const room = Math.max(0, window - used);
    const reported = tokenCount(report.bufferTokens) ?? (threshold != null ? window - threshold : 0);
    const buffer = Math.min(Math.max(0, reported), room);
    if (buffer > 0) rows.push({ id: BUFFER_ROW, tokens: buffer, share: share(buffer), percent: null, tone: "muted", items: [] });
    const free = room - buffer;
    if (free > 0) rows.push({ id: FREE_ROW, tokens: free, share: share(free), percent: null, tone: "free", items: [] });
    setRowPercents(rows, window);
  }

  const percent = window ? Math.min(100, Math.round((used / window) * 100)) : null;
  const left = threshold != null ? threshold - used : null;
  return {
    used,
    window,
    percent,
    level: contextLevel(percent),
    over: window ? Math.max(0, used - window) : 0,
    rows,
    totalOnly,
    estimated: report.countMethod === "estimate",
    autoCompact: left == null || left <= COMPACT_SOON_TOKENS ? null : { tokens: left },
  };
}

/** Sets each row's percent: its tokens as a share of the window, with one decimal. */
function setRowPercents(rows: ContextPanelRow[], window: number): void {
  for (const r of rows) r.percent = Math.round((r.tokens / window) * 1000) / 10;
}

/**
 * The stacked bar's segments. With more than `MAX_SEGMENTS` rows, the
 * smallest used rows fold into one "Other" segment; the buffer and free
 * space keep their own segments.
 */
export function barSegments(rows: readonly ContextPanelRow[]): ContextPanelRow[] {
  if (rows.length <= MAX_SEGMENTS) return [...rows];
  const tail = rows.filter((r) => r.id === BUFFER_ROW || r.id === FREE_ROW);
  const usedRows = rows.filter((r) => r.id !== BUFFER_ROW && r.id !== FREE_ROW);
  const keep = Math.max(0, MAX_SEGMENTS - tail.length - 1);
  const folded = usedRows.slice(keep);
  const tokens = folded.reduce((sum, r) => sum + r.tokens, 0);
  const share = folded.every((r) => r.share != null)
    ? folded.reduce((sum, r) => sum + (r.share as number), 0)
    : null;
  const percent = share == null ? null : Math.round(share * 1000) / 10;
  return [...usedRows.slice(0, keep), { id: OTHER_ROW, tokens, share, percent, tone: "other", items: [] }, ...tail];
}

/** A connector's tools, or the items without a connector (`source` null). */
export interface ContextItemGroup {
  source: string | null;
  /** The group's sum; null when the list leaves items out, since some may belong here. */
  tokens: number | null;
  items: ContextItem[];
}

/** `items` by source, the largest group first; items without a source come last, in their order. */
export function groupContextItems(items: readonly ContextItem[]): ContextItemGroup[] {
  const groups = new Map<string | null, ContextItem[]>();
  for (const item of items) {
    const source = item.source ?? null;
    const group = groups.get(source);
    if (group) group.push(item);
    else groups.set(source, [item]);
  }
  const complete = items.every((item) => item.name);
  const sum = (group: ContextItem[]) => group.reduce((total, item) => total + item.tokens, 0);
  return [...groups]
    .sort(([a, x], [b, y]) => Number(a === null) - Number(b === null) || sum(y) - sum(x))
    .map(([source, group]) => ({ source, tokens: complete ? sum(group) : null, items: group }));
}

/** The CSS color of a row's tone. */
export function toneColor(tone: ContextTone): string {
  if (tone === "free") return "color-mix(in oklab, var(--muted-foreground) 14%, transparent)";
  if (tone === "muted") return "color-mix(in oklab, var(--muted-foreground) 45%, transparent)";
  // Darker than the muted buffer beside it in the bar, so the two never look alike.
  if (tone === "other") return "color-mix(in oklab, var(--foreground) 65%, transparent)";
  return CATEGORY_TOKENS[tone.category] ?? "var(--muted-foreground)";
}

// Skynet has five chart tokens; the mode tokens give three more distinct hues
// that already pass contrast in both themes.
// Messages, usually the largest row, takes the brand color.
const CATEGORY_TOKENS = [
  "var(--chart-4)",
  "var(--chart-2)",
  "var(--mode-auto-accept-edits)",
  "var(--chart-3)",
  "var(--mode-supervised)",
  "var(--chart-5)",
  "var(--chart-1)",
  "var(--mode-auto)",
];

/** A row id as words, for an id the catalog does not name: `web_cache` → "Web cache". */
export function humanizeRowId(id: string): string {
  const words = id.replace(/[_-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : id;
}
