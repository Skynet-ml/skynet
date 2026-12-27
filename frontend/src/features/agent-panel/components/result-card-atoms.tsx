"use client";

import * as React from "react";
import { ArrowDown, ArrowUp } from "@/shared/ui/icons";

import { formatBlackboxDelta, formatBlackboxScore, scoreDecimals } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { TERMS } from "@/shared/lib/terms";
import { Badge } from "@/shared/ui/primitives/badge";
import { ScorePill } from "@/shared/ui/outcome-chip";

/**
 * Small shared primitives for the agent's read-tool result cards. These render
 * inside a ``ToolCallRow`` body (via ``customBody``), so they follow the same
 * neutral, theme-token palette the row uses — the warm card frame belongs to
 * the row, not to these atoms.
 */

export type Gain = { text: string; kind: "positive" | "negative" | "neutral" };

/**
 * Baseline→optimized delta in the scorer's raw units, with the decimals that the dashboard gives
 * the same run, so a small gain never reads as zero. Returns null when either endpoint is
 * missing. The server's ``improvement`` wins when present: it is positive when the run got
 * better, also for a ``minimize`` run, where ``optimized - baseline`` is negative (SKY-750).
 */
export function computeGain(
  baseline: number | null | undefined,
  optimized: number | null | undefined,
  improvement?: number | null,
): Gain | null {
  if (baseline == null || optimized == null) return null;
  if (!Number.isFinite(baseline) || !Number.isFinite(optimized)) return null;
  const gain =
    improvement != null && Number.isFinite(improvement) ? improvement : optimized - baseline;
  const decimals = scoreDecimals([baseline, optimized, gain]);
  const shown = Number(gain.toFixed(decimals));
  if (shown === 0) return { text: formatBlackboxScore(0, decimals), kind: "neutral" };
  return {
    text: formatBlackboxDelta(gain, decimals),
    kind: shown > 0 ? "positive" : "negative",
  };
}

/** One label/value cell in a metric grid; falls back to an em-dash on nullish. */
export function StatTile({
  label,
  value,
  valueDir,
}: {
  label: string;
  value: React.ReactNode;
  valueDir?: "ltr" | "rtl" | "auto";
}) {
  const empty = value == null || value === "";
  return (
    <div className="min-w-0">
      <div className="truncate text-[0.625rem] uppercase tracking-wide text-muted-foreground">
        {label}
      </div>
      <div
        dir={valueDir}
        className={cn(
          "truncate text-[0.75rem] tabular-nums",
          empty ? "text-muted-foreground/50" : "text-foreground/85",
        )}
      >
        {empty ? "—" : value}
      </div>
    </div>
  );
}

/** Run badge, localized via the shared TERMS vocabulary. */
export function TypeBadge() {
  return <Badge variant="secondary">{TERMS.optimizationTypeRun}</Badge>;
}

/**
 * Colored delta pill for a baseline→optimized metric pair. Renders
 * nothing when either side is missing, so callers can drop it in unconditionally.
 */
export function GainPill({
  baseline,
  optimized,
  improvement,
}: {
  baseline: number | null | undefined;
  optimized: number | null | undefined;
  improvement?: number | null;
}) {
  const gain = computeGain(baseline, optimized, improvement);
  if (!gain) return null;
  if (gain.kind === "neutral") {
    return (
      <span dir="ltr" className="font-mono text-[0.6875rem] tabular-nums text-muted-foreground">
        {gain.text}
      </span>
    );
  }
  const positive = gain.kind === "positive";
  const Icon = positive ? ArrowUp : ArrowDown;
  return (
    <ScorePill tone={positive ? "gain" : "loss"}>
      <Icon className="size-2.5" aria-hidden="true" />
      {gain.text}
    </ScorePill>
  );
}
