import type { BlackboxNamedScore, BlackboxRunResult, ProgressEvent } from "@/shared/types/api";
import { scoreDecimals } from "@/shared/lib/score-format";

/** The final run's score of the starting version; older runs stored it as `baseline_test_metric`. */
export function blackboxBaselineScore(result: BlackboxRunResult | null | undefined): number | null {
  return result?.baseline_score ?? result?.baseline_test_metric ?? null;
}

/** The final run's score of the winner; older runs stored it as `optimized_test_metric`. */
export function blackboxBestScore(result: BlackboxRunResult | null | undefined): number | null {
  return result?.best_score ?? result?.optimized_test_metric ?? null;
}

const SCORE_FIELDS: Record<string, readonly string[]> = {
  candidate: ["score"],
  candidate_rejected: ["proposal_score", "parent_score"],
};

/**
 * The decimals every score of one run shows, so one score reads the same in
 * the tree, the chart, the cards and the version list.
 */
export function runScoreDecimals(run: {
  progress_events?: ProgressEvent[] | null;
  blackbox_result?: BlackboxRunResult | null;
}): number {
  const result = run.blackbox_result;
  const scores: unknown[] = [
    blackboxBaselineScore(result),
    blackboxBestScore(result),
    result?.metric_improvement,
    ...(result?.versions ?? []).map((version) => version.score),
  ];
  for (const event of run.progress_events ?? []) {
    for (const field of SCORE_FIELDS[event.event ?? ""] ?? []) scores.push(event.metrics?.[field]);
  }
  return scoreDecimals(scores.filter((score) => typeof score === "number"));
}

/** Feedback text of a side-info mapping, when the scorer gave one. */
export function sideInfoFeedback(
  sideInfo: Record<string, unknown> | null | undefined,
): string | null {
  const feedback = sideInfo?.feedback;
  return typeof feedback === "string" && feedback.trim() ? feedback : null;
}

/**
 * Named scores carried in a side-info mapping. Current runs store
 * `{name: {score, feedback}}`; older runs may store `{name: number}`, read
 * with empty feedback. Anything else is skipped.
 */
export function sideInfoNamedScores(
  sideInfo: Record<string, unknown> | null | undefined,
): Record<string, BlackboxNamedScore> {
  const raw = sideInfo?.scores;
  if (raw == null || typeof raw !== "object" || Array.isArray(raw)) return {};
  const named: Record<string, BlackboxNamedScore> = {};
  for (const [name, value] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof value === "number") {
      named[name] = { score: value, feedback: "" };
    } else if (value != null && typeof value === "object") {
      const entry = value as Record<string, unknown>;
      if (typeof entry.score !== "number") continue;
      named[name] = {
        score: entry.score,
        feedback: typeof entry.feedback === "string" ? entry.feedback : "",
      };
    }
  }
  return named;
}
