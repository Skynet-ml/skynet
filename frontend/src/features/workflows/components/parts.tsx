"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  CheckCircle,
  Clock,
  MinusCircle,
  Pause,
  WarningCircle,
  XCircle,
  type Icon,
} from "@/shared/ui/icons";
import { MessageMarkdown, RawText } from "@/shared/ui/agent/lazy-message-markdown";
import { Button } from "@/shared/ui/primitives/button";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { RunStatus, WorkflowFile } from "../types";

export type MarkState = RunStatus | "failed" | "asks";

const MARKS: Record<Exclude<MarkState, "running" | "asks">, [Icon, string]> = {
  waiting: [Clock, "text-[var(--warning)]"],
  paused: [Pause, "text-[var(--danger)]"],
  completed: [CheckCircle, "text-[var(--success)]"],
  failed: [XCircle, "text-[var(--danger)]"],
  stopped: [WarningCircle, "text-muted-foreground"],
  cancelled: [XCircle, "text-muted-foreground"],
  skipped: [MinusCircle, "text-muted-foreground"],
};

/** The round state mark of a run or a step. */
export function StateMark({ state, label }: { state: MarkState; label: string }) {
  let mark: React.ReactNode;
  if (state === "running" || state === "asks") {
    mark = (
      <SidebarRowStatusMark status={state === "asks" ? "question" : "working"} label={label} />
    );
  } else {
    const [Mark, color] = MARKS[state];
    // The pause icon has no circle of its own; every mark in the line is round.
    mark = (
      <Mark
        role="img"
        aria-label={label}
        className={cn(
          state === "paused" ? "size-4 rounded-full border border-current p-[3px]" : "size-4",
          color,
        )}
      />
    );
  }
  return <span className="grid size-5 shrink-0 place-items-center">{mark}</span>;
}

export function IconAction({
  label,
  icon: Mark,
  ...props
}: { label: string; icon: Icon } & Omit<React.ComponentProps<typeof Button>, "children">) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        className="shrink-0 text-muted-foreground max-lg:size-11"
        {...props}
      >
        <Mark />
      </Button>
    </TooltipButton>
  );
}

export function Markdown({ children }: { children: string }) {
  return (
    <div dir="auto" className="min-w-0 text-sm break-words">
      <React.Suspense fallback={<RawText text={children} />}>
        <MessageMarkdown content={children} headingLevelOffset={3} />
      </React.Suspense>
    </div>
  );
}

/** Why a file does not run, in the words of the loader. */
export function Problems({ problems }: { problems: WorkflowFile["problems"] }) {
  return (
    <ul>
      {problems.map((problem) => (
        <li key={`${problem.line} ${problem.message}`}>
          {problem.line !== undefined && `${msg("workflows.line", { n: problem.line })} `}
          <bdi dir="ltr">{problem.message}</bdi>
        </li>
      ))}
    </ul>
  );
}

export function RowBones() {
  return (
    <div className="flex flex-col">
      {["w-3/4", "w-1/2", "w-2/3", "w-3/5", "w-1/2"].map((width, n) => (
        <div key={n} className="flex gap-2.5 border-b border-border/40 px-4 py-3.5">
          <Bone className="size-4 rounded-full!" />
          <div className="flex flex-1 flex-col gap-2">
            <Bone className={cn("h-3.5", width)} />
            <Bone className="h-2.5 w-2/5" />
          </div>
        </div>
      ))}
    </div>
  );
}
