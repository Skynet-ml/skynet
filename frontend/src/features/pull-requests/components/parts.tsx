"use client";

import * as React from "react";

import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { StatusDot, type StatusTone } from "@/shared/ui/status-badge";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { GitMerge, GitPullRequest, type Icon } from "@/shared/ui/icons";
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

/** A status in words, with its dot. */
export function Mark({ tone, children }: { tone: StatusTone; children: React.ReactNode }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5 text-xs">
      <StatusDot status={tone} size="sm" />
      <span className="truncate">{children}</span>
    </span>
  );
}

export function IconAction({
  label,
  icon: Mark,
  className,
  ...props
}: { label: string; icon: Icon } & Omit<React.ComponentProps<typeof Button>, "children">) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        className={cn("shrink-0 text-muted-foreground max-lg:size-11", className)}
        {...props}
      >
        <Mark />
      </Button>
    </TooltipButton>
  );
}

/** A text box with one send button: a comment or a reply. */
export function WriteBox({
  hint,
  action,
  onSend,
}: {
  hint: string;
  action: string;
  onSend: (body: string) => void;
}) {
  const [body, setBody] = React.useState("");
  const send = () => {
    if (!body.trim()) return;
    onSend(body.trim());
    setBody("");
  };
  return (
    <div className="flex items-end gap-2">
      <Textarea
        dir="auto"
        rows={1}
        value={body}
        aria-label={hint}
        placeholder={hint}
        className="min-h-9 flex-1 text-sm"
        onChange={(event) => setBody(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) send();
        }}
      />
      <Button type="button" variant="secondary" disabled={!body.trim()} onClick={send}>
        {action}
      </Button>
    </div>
  );
}
