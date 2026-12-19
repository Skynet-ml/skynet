import type { AgentToolCall } from "@/shared/ui/agent/types";

import type { FileChange } from "./types";

/** The kind of each line of a unified diff: an added or removed line, a hunk header, or other text. */
export function diffLineKinds(diff: string): Array<"add" | "remove" | "hunk" | "other"> {
  // Lines left in the current hunk, from its "@@ -a,old +b,new @@" header. A
  // "+++" or "---" line is a file header only outside a hunk; inside one it is
  // a changed line whose text starts with "++" or "--".
  let oldLeft = 0;
  let newLeft = 0;
  return diff.split("\n").map((line) => {
    const hunk = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(line);
    if (hunk) {
      oldLeft = Number(hunk[1] ?? 1);
      newLeft = Number(hunk[2] ?? 1);
      return "hunk";
    }
    const inHunk = oldLeft > 0 || newLeft > 0;
    if (line.startsWith("+") && (inHunk || !line.startsWith("+++"))) {
      newLeft -= 1;
      return "add";
    }
    if (line.startsWith("-") && (inHunk || !line.startsWith("---"))) {
      oldLeft -= 1;
      return "remove";
    }
    if (line.startsWith(" ")) {
      oldLeft -= 1;
      newLeft -= 1;
    }
    return "other";
  });
}

/** Added and removed lines over a call's unified diffs, as T3 Code's diff stat; null with no diff lines. */
export function diffStat(changes: readonly FileChange[]): { additions: number; deletions: number } | null {
  let additions = 0;
  let deletions = 0;
  for (const c of changes) {
    for (const kind of diffLineKinds(c.diff)) {
      if (kind === "add") additions += 1;
      else if (kind === "remove") deletions += 1;
    }
  }
  return additions || deletions ? { additions, deletions } : null;
}

/** T3 Code's elapsed time parts: seconds under a minute, then minutes and seconds, then hours and minutes. */
export function elapsedParts(
  ms: number,
):
  | { unit: "s"; seconds: number }
  | { unit: "m"; minutes: number; seconds: string }
  | { unit: "h"; hours: number; minutes: string } {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(seconds / 60);
  if (minutes === 0) return { unit: "s", seconds };
  const hours = Math.floor(minutes / 60);
  if (hours === 0) return { unit: "m", minutes, seconds: String(seconds % 60).padStart(2, "0") };
  return { unit: "h", hours, minutes: String(minutes % 60).padStart(2, "0") };
}

/** A subagent's settled and total own calls, as T3 Code's "settled/total" count. */
export function subagentProgress(children: readonly AgentToolCall[]): { settled: number; total: number } {
  return { settled: children.filter((c) => c.status !== "running").length, total: children.length };
}
