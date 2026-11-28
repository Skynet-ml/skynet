"use client";

import { CaseResult } from "@/features/trajectory";
import { msg } from "@/shared/lib/messages";
import { sideInfoFeedback, sideInfoNamedScores } from "@/shared/lib/blackbox-scores";

/** The scorer's feedback and named scores on one version, as the run recorded them. */
export function VersionFeedback({ sideInfo }: { sideInfo: Record<string, unknown> }) {
  const feedback = sideInfoFeedback(sideInfo);
  const named = sideInfoNamedScores(sideInfo);
  if (!feedback && Object.keys(named).length === 0) return null;
  // The run marks a minimize named score with `direction: "minimize"` in the saved side info.
  const raw = sideInfo.scores as Record<string, { direction?: unknown } | null> | undefined;
  const scores = Object.fromEntries(
    Object.entries(named).map(([name, entry]) => [
      name,
      { ...entry, direction: raw?.[name]?.direction === "minimize" ? ("minimize" as const) : null },
    ]),
  );
  return (
    <section
      aria-label={msg("optimization.blackbox.versions.feedback")}
      className="rounded-lg border border-border/50 bg-muted/20 px-3 py-2.5"
    >
      <CaseResult feedback={feedback} scores={scores} />
    </section>
  );
}
