// The patterns come from T3 Code (MIT license), so both hide the same details.
const PRIVATE = new RegExp(
  [
    /[\w.+%-]{1,64}@[\w.-]+\.[a-z]{2,}/,
    /\b(?:\d{1,3}\.){3}\d{1,3}\b/,
    /(?:[\da-f]{0,4}:){3,7}[\da-f]{0,4}|[\da-f]{0,4}::[\da-f]{1,4}\b/,
    /\b(?:sk[-_]|gh[pousr]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA|npm_|hf_)[\w-]{8,}/,
    /\b(?:bearer\s+|[\w-]{0,64}(?:api[_-]?key|token|password|secret)\b["']?\s*[:=]\s*["']?)[\w.+/%=~-]{6,}/,
    /(?:US\$|[$€£₪])\s?\d[\d,.\u00a0\u202f]*|\b\d[\d,.\u00a0\u202f]{0,32}\s?(?:US\$|\$US\b|[$€£₪]|USD\b)/,
  ]
    .map((pattern) => pattern.source)
    .join("|"),
  "gi",
);

/** The start and end of each private detail in a text. */
export function findPrivateText(text: string): Array<[start: number, end: number]> {
  return Array.from(text.matchAll(PRIVATE), (match) => [
    match.index,
    match.index + match[0].length,
  ]);
}
