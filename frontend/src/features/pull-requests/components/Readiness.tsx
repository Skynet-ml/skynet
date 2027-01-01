"use client";

import * as React from "react";

import { Button } from "@/shared/ui/primitives/button";
import { StatusDot, type StatusTone } from "@/shared/ui/status-badge";
import { text } from "../text";
import type { ChatTask, PullCheck, PullDetail, PullSummary } from "../types";
import { CHECKS_TONE, REVIEW_TONE } from "./parts";

const CHECK_TONE: Record<PullCheck["status"], StatusTone> = {
  pending: "running",
  "action-required": "pending",
  success: "success",
  failure: "failed",
  skipped: "cancelled",
  neutral: "cancelled",
  cancelled: "cancelled",
};
const CONFLICT = {
  mergeable: { tone: "success", name: "no_conflict" },
  conflicting: { tone: "failed", name: "conflict" },
  unknown: { tone: "pending", name: "unknown_conflict" },
} as const;

function Line({
  tone,
  label,
  children,
}: {
  tone: StatusTone;
  label: string;
  children?: React.ReactNode;
}) {
  return (
    <li className="flex min-h-9 items-center gap-2.5 text-sm">
      <StatusDot status={tone} />
      <span className="min-w-0 flex-1 break-words">{label}</span>
      {children}
    </li>
  );
}

/** What stands between this pull request and its merge, each with its fix. */
export function Readiness({
  pull,
  detail,
  linked = false,
  onChat,
  onUpdateBranch,
}: {
  pull: PullSummary;
  detail: PullDetail;
  /** The link that opened the pull request names its checks. */
  linked?: boolean;
  /** Absent: this browser may start no chat. */
  onChat?: (task: ChatTask) => void;
  onUpdateBranch: () => void;
}) {
  const [showChecks, setShowChecks] = React.useState(linked);
  React.useEffect(() => {
    if (linked) setShowChecks(true);
  }, [linked]);
  const base = pull.baseBranch;
  const conflict = CONFLICT[pull.mergeability];
  const fix = (task: ChatTask, name: Parameters<typeof text>[0]) => onChat && (
    <Button type="button" variant="ghost" size="xs" onClick={() => onChat(task)}>
      {text(name)}
    </Button>
  );
  return (
    <ul className="flex flex-col">
      <Line tone={CHECKS_TONE[pull.checks]} label={text(`checks_${pull.checks}`)}>
        {pull.checks === "failing" && fix("fix-checks", "fix_checks")}
        {detail.checks.length > 0 && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            aria-expanded={showChecks}
            onClick={() => setShowChecks(!showChecks)}
          >
            {text(showChecks ? "hide_checks" : "show_checks")}
          </Button>
        )}
      </Line>
      {showChecks && (
        <li>
          <ul className="mb-1 flex flex-col gap-1.5 ps-[18px] text-xs">
            {detail.checks.map((check) => (
              <li key={check.name} className="flex min-w-0 items-center gap-2">
                <StatusDot status={CHECK_TONE[check.status]} size="sm" />
                {check.url ? (
                  <a
                    href={check.url}
                    target="_blank"
                    rel="noreferrer"
                    dir="ltr"
                    className="truncate underline-offset-4 hover:underline"
                  >
                    {check.name}
                  </a>
                ) : (
                  <bdi className="truncate">{check.name}</bdi>
                )}
                {check.description && (
                  <bdi className="ms-auto shrink-0 text-muted-foreground">{check.description}</bdi>
                )}
              </li>
            ))}
          </ul>
        </li>
      )}
      <Line tone={REVIEW_TONE[pull.review]} label={text(`review_${pull.review}`)}>
        {pull.review === "changes-requested" && fix("answer-reviews", "answer_reviews")}
      </Line>
      <Line tone={conflict.tone} label={text(conflict.name, { base })}>
        {pull.mergeability === "conflicting" && fix("fix-conflicts", "fix_conflicts")}
      </Line>
      {detail.behindBy > 0 && (
        <Line tone="pending" label={text("behind", { n: detail.behindBy, base })}>
          {detail.actions.includes("update-branch") && (
            <Button type="button" variant="ghost" size="xs" onClick={onUpdateBranch}>
              {text("action_update-branch")}
            </Button>
          )}
        </Line>
      )}
      {detail.queue ? (
        <Line
          tone={detail.queue.state === "unmergeable" ? "failed" : "running"}
          label={
            detail.queue.position === null
              ? text(`queue_${detail.queue.state}`)
              : `${text(`queue_${detail.queue.state}`)} (#${detail.queue.position})`
          }
        />
      ) : (
        detail.autoMerge && <Line tone="running" label={text("auto_on")} />
      )}
      {detail.queueRemoval && <Line tone="failed" label={text("queue_removed")} />}
    </ul>
  );
}
