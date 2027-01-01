import type { DiffLine } from "@/features/submit/diff";
import type { Guide, GuideExcerpt, GuideFile, GuideRun } from "./types";

/**
 * What the tab shows for the commit that is there now. A failure of an older commit says nothing
 * about this one, so it does not show.
 */
export function guideView(guide: Guide | null, run: GuideRun | null, head: string) {
  const running = run?.status === "running";
  const failed = run?.status === "failed" && run.head === head;
  return {
    screen: guide ? "ready" : running ? "running" : failed ? "failed" : "none",
    stale: guide !== null && guide.head !== head,
    running,
    failed,
  } as const;
}

/**
 * The lines of one excerpt. When it starts with an added line, the lines that it replaces come
 * along, so that the reader sees the change and not only its result.
 */
export function excerptLines(file: GuideFile | undefined, excerpt: GuideExcerpt): DiffLine[] {
  const inRange = (line: DiffLine) => {
    const at = excerpt.side === "new" ? line.newNo : line.oldNo;
    return at !== undefined && at >= excerpt.start && at <= excerpt.end;
  };
  return (file?.hunks ?? []).flatMap((hunk) => {
    let first = hunk.findIndex(inRange);
    if (first < 0) return [];
    const last = hunk.findLastIndex(inRange);
    if (hunk[first]?.kind === "add") while (hunk[first - 1]?.kind === "del") first -= 1;
    return hunk.slice(first, last + 1);
  });
}
