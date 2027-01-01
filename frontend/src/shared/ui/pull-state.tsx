"use client";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { GitMerge, GitPullRequest } from "@/shared/ui/icons";

interface PullMark {
  state: "open" | "closed" | "merged";
  isDraft: boolean;
}

export const stateName = (pull: PullMark) =>
  msg(`pull_requests.state_${pull.state === "open" && pull.isDraft ? "draft" : pull.state}`);

const stateColor = (pull: PullMark) => {
  if (pull.state === "closed") return "text-[var(--danger)]";
  if (pull.state === "open" && pull.isDraft) return "text-muted-foreground";
  return pull.state === "merged" ? "text-[var(--status-success)]" : "text-[var(--success)]";
};

/** The mark of a pull request's state. `label` replaces the name of the state for a screen reader. */
export function StateIcon({
  pull,
  label,
  className,
}: {
  pull: PullMark;
  label?: string;
  className?: string;
}) {
  const Mark = pull.state === "merged" ? GitMerge : GitPullRequest;
  return (
    <Mark
      role="img"
      aria-label={label ?? stateName(pull)}
      className={cn("size-4 shrink-0", stateColor(pull), className)}
    />
  );
}

/** The engine names a draft as a state of its own. */
export const pullMark = (state: "open" | "draft" | "closed" | "merged"): PullMark => ({
  state: state === "draft" ? "open" : state,
  isDraft: state === "draft",
});
