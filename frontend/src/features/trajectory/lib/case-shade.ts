/**
 * The colour of a case cell. A scorer's score has no fixed scale, so a cell
 * shades by its rank in the set: the worst score is rust, the best is olive.
 * A minimize run flips the order, so its lowest score reads as the best.
 */

export interface CaseShade {
  background: string;
  color: string;
}

/**
 * Where a score ranks in a set, from 0 (the worst) to 1 (the best).
 *
 * Args:
 *   score: The score to place.
 *   scores: Every score of the set, the score included.
 *   minimize: Whether a lower score is better.
 *
 * Returns:
 *   The rank as 0..1; 0.5 when the set has one distinct score.
 */
export function caseRank(score: number, scores: readonly number[], minimize: boolean): number {
  const distinct = [...new Set(scores)].sort((a, b) => a - b);
  if (distinct.length < 2) return 0.5;
  const below = distinct.filter((value) => value < score).length;
  const t = Math.min(1, below / (distinct.length - 1));
  return minimize ? 1 - t : t;
}

/** The cell colours of a score, by its rank in the set. */
export function caseShade(score: number, scores: readonly number[], minimize: boolean): CaseShade {
  const t = caseRank(score, scores, minimize);
  const mix = (from: number, to: number) => Math.round(from + (to - from) * t);
  return {
    background: `rgb(${mix(168, 138)}, ${mix(90, 154)}, ${mix(59, 91)})`,
    color: t >= 0.5 ? "#2a3812" : "#4a1c0a",
  };
}
