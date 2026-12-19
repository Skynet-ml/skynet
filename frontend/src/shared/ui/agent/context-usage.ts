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

/**
 * The tooltip's breakdown lines, as T3 Code's context tooltip: the input
 * tokens (with the cached part only when some are cached), the output tokens,
 * and the cost. A count the CLI did not report gives no line.
 */
export function breakdownLines(
  b: ContextBreakdown | null | undefined,
): Array<
  | { line: "input"; tokens: number }
  | { line: "input_cached"; tokens: number; cached: number }
  | { line: "output"; tokens: number }
  | { line: "cost"; usd: number }
> {
  if (!b) return [];
  const out: ReturnType<typeof breakdownLines> = [];
  if (b.inputTokens != null) {
    out.push(
      b.cachedInputTokens != null && b.cachedInputTokens > 0
        ? { line: "input_cached", tokens: b.inputTokens, cached: b.cachedInputTokens }
        : { line: "input", tokens: b.inputTokens },
    );
  }
  if (b.outputTokens != null) out.push({ line: "output", tokens: b.outputTokens });
  if (b.costUsd != null) out.push({ line: "cost", usd: b.costUsd });
  return out;
}

/** One context row as the backend reports it: a category id and its tokens. */
export interface ContextRowReport {
  id: string;
  tokens: number;
}

/**
 * A chat turn's `context_usage` report: the exact total, the window, the
 * auto-compaction threshold and the Claude Code rows. A route without a split
 * sends no rows; a count the route did not report is null or absent.
 */
export interface ContextReport extends ContextBreakdown {
  usedTokens: number | null;
  contextWindow: number | null;
  reasoningTokens?: number | null;
  autoCompactThreshold?: number | null;
  bufferTokens?: number | null;
  rows?: readonly ContextRowReport[];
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
/** Within this many tokens of the threshold, auto-compaction is "soon". */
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
  /** `share` as a percent with one decimal; all rows add up to 100.0 within the window. Null without a window. */
  percent: number | null;
  tone: ContextTone;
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
  /** True when the route sent no split, so one total row stands for all of it. */
  totalOnly: boolean;
  /** Used rows largest first, then the autocompact buffer, then free space. */
  rows: ContextPanelRow[];
  /** Null without a known threshold. */
  autoCompact: { soon: true } | { soon: false; tokens: number } | null;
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
  for (const row of report.rows ?? []) {
    const tokens = tokenCount(row?.tokens);
    if (typeof row?.id !== "string" || !row.id || tokens == null) continue;
    split.set(row.id, (split.get(row.id) ?? 0) + tokens);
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
    .map(([id, tokens]) => ({ id, tokens, share: share(tokens), percent: null, tone: toneOf(id) }))
    .sort((a, b) => b.tokens - a.tokens);

  const threshold =
    tokenCount(report.autoCompactThreshold) ??
    (window && tokenCount(report.bufferTokens) != null ? window - (report.bufferTokens as number) : null);
  if (window) {
    const room = Math.max(0, window - used);
    const reported = tokenCount(report.bufferTokens) ?? (threshold != null ? window - threshold : 0);
    const buffer = Math.min(Math.max(0, reported), room);
    if (buffer > 0) rows.push({ id: BUFFER_ROW, tokens: buffer, share: share(buffer), percent: null, tone: "muted" });
    const free = room - buffer;
    if (free > 0) rows.push({ id: FREE_ROW, tokens: free, share: share(free), percent: null, tone: "free" });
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
    totalOnly,
    rows,
    autoCompact: left == null ? null : left <= COMPACT_SOON_TOKENS ? { soon: true } : { soon: false, tokens: left },
  };
}

/** `tokens` as an exact, unrounded share of `base`, in tenths of a percent. */
const exactTenths = (tokens: number, base: number) => (tokens / base) * 1000;

/**
 * Rounds `rows` to percents of `base` with one decimal that add up to `target`
 * tenths: each row takes its floor in tenths, and the rows with the largest
 * remainders take the missing tenths.
 */
function roundToTarget(rows: ContextPanelRow[], base: number, target: number): void {
  const exact = rows.map((r) => exactTenths(r.tokens, base));
  const tenths = exact.map(Math.floor);
  let missing = target - tenths.reduce((sum, t) => sum + t, 0);
  const order = rows.map((_, i) => i).sort((a, b) => (exact[b]! % 1) - (exact[a]! % 1));
  for (const i of order) {
    if (missing <= 0) break;
    tenths[i]!++;
    missing--;
  }
  rows.forEach((r, i) => (r.percent = tenths[i]! / 10));
}

/**
 * Sets each row's percent, with one decimal. The used rows add up to the used
 * share, which stops at 100.0: over the window they share 100.0% by their own
 * total, by largest remainder. The buffer and free space take the rest of the window.
 */
function setRowPercents(rows: ContextPanelRow[], window: number): void {
  const tail = rows.filter((r) => r.id === BUFFER_ROW || r.id === FREE_ROW);
  const usedRows = rows.filter((r) => r.id !== BUFFER_ROW && r.id !== FREE_ROW);
  const sum = (list: ContextPanelRow[]) => list.reduce((total, r) => total + r.tokens, 0);
  const usedBase = Math.max(window, sum(usedRows));
  const usedTarget = Math.round(exactTenths(sum(usedRows), usedBase));
  roundToTarget(usedRows, usedBase, usedTarget);
  const allTarget = Math.min(1000, Math.round(exactTenths(sum(rows), window)));
  roundToTarget(tail, window, Math.max(0, allTarget - usedTarget));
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
  const percent = folded.every((r) => r.percent != null)
    ? Math.round(folded.reduce((sum, r) => sum + (r.percent as number) * 10, 0)) / 10
    : null;
  return [...usedRows.slice(0, keep), { id: OTHER_ROW, tokens, share, percent, tone: "other" }, ...tail];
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
