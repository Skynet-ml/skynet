/**
 * The math of the token usage chart and the limit cards: the y scale, the
 * smooth line, the pace of a limit window, and the provider colors.
 *
 * Ported from T3 Code's usage page (apps/web/src/components/usage/
 * UsageProviderChart.tsx, usageProviders.ts, usageBreakdown.ts and
 * UsageLimits.tsx), MIT License, Copyright (c) T3 Tools Inc.
 */

export const VIEW_WIDTH = 960;
export const VIEW_HEIGHT = 260;
export const PLOT_TOP = 8;
export const TICK_COUNT = 4;

/** The CLIs whose local logs the token report reads, plus Antigravity, which has limits only. */
export type UsageProvider =
  | "claude"
  | "codex"
  | "antigravity"
  | "pi"
  | "opencode"
  | "muse"
  | "grok";

/** One color per provider, as T3 Code uses; there are no per-model colors. */
export const PROVIDER_COLORS: Readonly<Record<UsageProvider, string>> = {
  codex: "var(--contrast-foreground)",
  claude: "#d97757",
  grok: "color-mix(in oklab, var(--contrast-foreground) 72%, var(--background))",
  opencode: "#5b9bbd",
  antigravity: "#8c7bd1",
  pi: "#4d9f8a",
  muse: "#0866ff",
};

/** A gray between the background (0) and the text color (100), for the share bar segments. */
export function ink(percent: number): string {
  return `color-mix(in oklab, var(--foreground) ${percent}%, var(--background))`;
}

/**
 * A y scale with round steps: the step is 1, 2, 5 or 10 times a power of ten.
 *
 * Args:
 *   peak: The largest value on the chart.
 *   count: About how many steps to use.
 *   minStep: The smallest step, so labels in whole tokens or cents never repeat.
 *
 * Returns:
 *   The top of the scale and its ticks from 0.
 */
export function niceScale(
  peak: number,
  count: number,
  minStep: number,
): { max: number; ticks: number[] } {
  if (peak <= 0) return { max: 0, ticks: [0] };
  const rawStep = peak / count;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const normalized = rawStep / magnitude;
  const step = Math.max(
    (normalized > 5 ? 10 : normalized > 2 ? 5 : normalized > 1 ? 2 : 1) * magnitude,
    minStep,
  );
  const max = Math.ceil(peak / step) * step;
  const ticks: number[] = [];
  for (let value = 0; value <= max + step * 1e-6; value += step) ticks.push(value);
  return { max, ticks };
}

/** The y of a value in the view box; an empty scale puts every point on the base line. */
export function valueToY(value: number, max: number): number {
  return max === 0 ? VIEW_HEIGHT : VIEW_HEIGHT - (value / max) * (VIEW_HEIGHT - PLOT_TOP);
}

export interface Point {
  x: number;
  y: number;
}

/** Fritsch-Carlson tangents, so the curve never overshoots a data point. */
export function monotoneTangents(points: readonly Point[]): number[] {
  const count = points.length;
  if (count < 2) return [0];
  const slopes: number[] = [];
  for (let index = 0; index < count - 1; index += 1) {
    const dx = points[index + 1]!.x - points[index]!.x;
    const dy = points[index + 1]!.y - points[index]!.y;
    slopes.push(dx === 0 ? 0 : dy / dx);
  }
  const tangents = Array.from({ length: count }, () => 0);
  tangents[0] = slopes[0] ?? 0;
  tangents[count - 1] = slopes[count - 2] ?? 0;
  for (let index = 1; index < count - 1; index += 1) {
    const previous = slopes[index - 1] ?? 0;
    const next = slopes[index] ?? 0;
    tangents[index] = previous * next <= 0 ? 0 : (previous + next) / 2;
  }
  for (let index = 0; index < count - 1; index += 1) {
    const slope = slopes[index] ?? 0;
    if (slope === 0) {
      tangents[index] = 0;
      tangents[index + 1] = 0;
      continue;
    }
    const a = tangents[index]! / slope;
    const b = tangents[index + 1]! / slope;
    const magnitude = a * a + b * b;
    if (magnitude > 9) {
      const scale = 3 / Math.sqrt(magnitude);
      tangents[index] = scale * a * slope;
      tangents[index + 1] = scale * b * slope;
    }
  }
  return tangents;
}

/** The SVG path of a smooth line through the points, with bezier handles at a third of each gap. */
export function linePath(points: readonly Point[]): string {
  if (points.length < 2) return "";
  const tangents = monotoneTangents(points);
  const f = (value: number) => value.toFixed(2);
  let path = `M${f(points[0]!.x)},${f(points[0]!.y)}`;
  for (let index = 0; index < points.length - 1; index += 1) {
    const from = points[index]!;
    const to = points[index + 1]!;
    const dx = to.x - from.x;
    const c1 = { x: from.x + dx / 3, y: from.y + (tangents[index]! * dx) / 3 };
    const c2 = { x: to.x - dx / 3, y: to.y - (tangents[index + 1]! * dx) / 3 };
    path += ` C${f(c1.x)},${f(c1.y)} ${f(c2.x)},${f(c2.y)} ${f(to.x)},${f(to.y)}`;
  }
  return path;
}

/** Close a line path down to the base line, for the light area under it. */
export function areaPath(line: string): string {
  return line === "" ? "" : `${line} L${VIEW_WIDTH},${VIEW_HEIGHT} L0,${VIEW_HEIGHT} Z`;
}

/** The point index under the pointer, from its x as a fraction of the plot width. */
export function hoverIndex(fraction: number, count: number): number | null {
  if (count === 0) return null;
  return Math.min(count - 1, Math.max(0, Math.round(fraction * (count - 1))));
}

export type Pace = "ahead" | "on" | "under";

/** The length of each limit window, in minutes. */
export const WINDOW_MINUTES = { "5h": 300, "7d": 10_080 } as const;

/**
 * Where a limit window is: how much is left, how much of its time passed, and the pace.
 *
 * Args:
 *   usedPercent: The used share of the limit, 0 to 100.
 *   resetsAt: When the window resets, or null when the CLI does not say.
 *   windowMinutes: The window length, or null when it is not known.
 *   now: The current time in ms.
 *
 * Returns:
 *   ``remaining`` in whole percent. ``elapsed`` (0 to 1) and ``pace`` are null without a
 *   reset time or window length. The pace is ahead when the use is more than 5 points
 *   over an even spend, under when it is more than 5 points below it.
 */
export function limitPace(
  usedPercent: number,
  resetsAt: string | null,
  windowMinutes: number | null,
  now: number,
): { remaining: number; elapsed: number | null; pace: Pace | null } {
  const used = Math.min(100, Math.max(0, usedPercent));
  const remaining = Math.round(100 - used);
  const reset = resetsAt === null ? Number.NaN : Date.parse(resetsAt);
  if (windowMinutes === null || Number.isNaN(reset))
    return { remaining, elapsed: null, pace: null };
  const length = windowMinutes * 60_000;
  const elapsed = Math.min(1, Math.max(0, (length - (reset - now)) / length));
  const gap = used - elapsed * 100;
  return { remaining, elapsed, pace: gap > 5 ? "ahead" : gap < -5 ? "under" : "on" };
}
