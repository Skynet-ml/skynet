"use client";

import type { StatusTone } from "@/shared/ui/status-badge";
import { GitMerge, GitPullRequest } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { text } from "../text";
import type { ChecksState, PullSummary, ReviewDecision } from "../types";

export const CHECKS_TONE: Record<ChecksState, StatusTone> = {
  passing: "success",
  failing: "failed",
  pending: "running",
  none: "cancelled",
};
export const REVIEW_TONE: Record<ReviewDecision, StatusTone> = {
  approved: "success",
  "changes-requested": "failed",
  "review-required": "pending",
  none: "cancelled",
};

export const stateName = (pull: PullSummary) =>
  text(`state_${pull.state === "open" && pull.isDraft ? "draft" : pull.state}`);

const stateColor = (pull: PullSummary) => {
  if (pull.state === "closed") return "text-[var(--danger)]";
  if (pull.state === "open" && pull.isDraft) return "text-muted-foreground";
  return pull.state === "merged" ? "text-[var(--status-success)]" : "text-[var(--success)]";
};

export function StateIcon({ pull, className }: { pull: PullSummary; className?: string }) {
  const Mark = pull.state === "merged" ? GitMerge : GitPullRequest;
  return (
    <Mark
      role="img"
      aria-label={stateName(pull)}
      className={cn("size-4 shrink-0", stateColor(pull), className)}
    />
  );
}
