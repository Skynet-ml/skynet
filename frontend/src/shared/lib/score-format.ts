const SCORE_DECIMALS = 4;
const SCORE_DECIMALS_MAX = 6;

/**
 * How many decimals a group of raw scores needs, so they all show the same
 * number of digits and line up. Four at most, or up to six when two different
 * scores, or a small gain and zero, would look equal.
 */
export function scoreDecimals(values: Iterable<number | null | undefined>): number {
  const scores = new Set([0]);
  for (const value of values) if (value != null && Number.isFinite(value)) scores.add(value);
  let needed = 0;
  for (const score of scores) {
    const [, fraction = ""] = String(Number(score.toFixed(SCORE_DECIMALS))).split(".");
    needed = Math.max(needed, fraction.length);
  }
  const shown = (decimals: number) =>
    new Set([...scores].map((score) => Number(score.toFixed(decimals)) + 0)).size;
  // Compared at the most decimals: float noise (0.1 + 0.2) is no difference.
  while (needed < SCORE_DECIMALS_MAX && shown(needed) < shown(SCORE_DECIMALS_MAX)) needed += 1;
  return needed;
}

// Black-box ("optimize anything") scores are raw scorer values — never a 0–100
// percentage — so they format verbatim instead of through formatPercent. Scores
// that stand together pass the decimals of their group (scoreDecimals).
export function formatBlackboxScore(value: number | null | undefined, decimals?: number): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const rounded = Number(value.toFixed(decimals ?? SCORE_DECIMALS)) + 0;
  return decimals === undefined ? String(rounded) : rounded.toFixed(decimals);
}

export function formatBlackboxDelta(value: number | null | undefined, decimals?: number): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = formatBlackboxScore(value, decimals);
  return text.startsWith("-") ? text : `+${text}`;
}
