import type { ContextReport } from "@/shared/ui/agent/context-usage";

/**
 * Merge a report that came while the turn still works with the last full report.
 *
 * Args:
 *   earlier: The report on show for the same model, or null.
 *   live: The new numbers. They name no cost and no rows.
 *
 * Returns:
 *   The new numbers with the earlier cost and limits. The earlier rows stay
 *   only while the context grows: after a compaction they no longer fit. The
 *   count method goes with the rows it describes.
 */
export function liveContextReport(earlier: ContextReport | null | undefined, live: ContextReport): ContextReport {
  if (!earlier) return live;
  const grew = (live.usedTokens ?? 0) >= (earlier.usedTokens ?? 0);
  const { countMethod: earlierMethod, ...rest } = earlier;
  const countMethod =
    (!live.rows && grew && earlier.rows?.length ? earlierMethod : undefined) ?? live.countMethod;
  return {
    ...rest,
    ...live,
    contextWindow: live.contextWindow ?? earlier.contextWindow,
    costUsd: live.costUsd ?? earlier.costUsd,
    rows: live.rows ?? (grew ? earlier.rows : undefined),
    ...(countMethod ? { countMethod } : {}),
  };
}
