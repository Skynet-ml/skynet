"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { formatElapsed, formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { BackLink } from "@/shared/ui/back-link";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import { GitPullRequest, LinkSimple, Square, WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone } from "@/shared/ui/skeleton";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { secondsBetween } from "../lib/steps";
import type {
  Load,
  RunActions,
  WorkflowLink,
  WorkflowQuestion,
  WorkflowRun,
  WorkflowRunDetail,
} from "../types";
import { PausedBox, QuestionBox } from "./NeedsYou";
import { IconAction, Markdown, StateMark } from "./parts";
import { RunSteps } from "./RunSteps";

const LIVE = ["running", "waiting", "paused"];

export interface RunViewProps {
  run: WorkflowRun;
  /** Null while the steps load. */
  detail: WorkflowRunDetail | null;
  load: Load;
  /** The questions of this run, answered ones too. */
  questions: WorkflowQuestion[];
  /** Reasons that the user wrote and did not send, by question name. */
  reasons: Record<string, string>;
  setReason: (name: string, reason: string) => void;
  actions: RunActions;
  onBack?: () => void;
}

/** One run. The page and the pane beside a chat both show this part. */
export function RunView({
  run,
  detail,
  load,
  questions,
  reasons,
  setReason,
  actions,
  onBack,
}: RunViewProps) {
  const [stopping, setStopping] = React.useState(false);
  const mayStop = usePairedMay("POST /local/engine/v1/workflows/cancel");
  const live = LIVE.includes(run.status);
  const open = live ? questions.find((question) => !question.answer) : undefined;
  const time = formatElapsed(secondsBetween(run.startedAt, run.endedAt));

  let body: React.ReactNode;
  if (load === "failed") {
    body = (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("workflows.run_failed")}
        action={{ label: msg("workflows.retry"), onClick: () => actions.reloadRun(run.id) }}
      />
    );
  } else if (load === "loading" || !detail) {
    body = <LoadingState name="workflow-run" skeleton={<StepBones />} />;
  } else {
    body = (
      <>
        {detail.links.length > 0 && (
          <ul aria-label={msg("workflows.links")} className="border-b border-border/40 px-4 py-2">
            {detail.links.map((link) => (
              <li key={link.url}>
                <TouchedLink link={link} />
              </li>
            ))}
          </ul>
        )}
        <RunSteps
          run={run}
          steps={detail.steps}
          questions={questions}
          runs={detail.children}
          onOpenChat={actions.openChat}
          onOpenRun={actions.openRun}
        />
        {!live && (run.result || run.detail) && (
          <section className="flex flex-col gap-1 border-t border-border/40 px-4 py-4">
            <h3 className="text-sm! font-semibold!">
              {msg(run.result ? "workflows.result" : `workflows.state_${run.status}`)}
            </h3>
            <Markdown>{run.result ?? run.detail ?? ""}</Markdown>
          </section>
        )}
      </>
    );
  }

  return (
    <article className="flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 border-b border-border/60 px-4 pt-4 pb-3">
        {onBack && <BackLink label={msg("workflows.back")} onClick={onBack} />}
        <div className="flex items-start justify-between gap-3">
          <h2 dir="auto" className="min-w-0 flex-1 text-lg! font-semibold break-words">
            {run.title}
          </h2>
          {live && (
            <IconAction label={msg("workflows.stop")} icon={Square} disabled={!mayStop} onClick={() => setStopping(true)} />
          )}
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="flex items-center gap-1 text-foreground">
            <StateMark state={open ? "asks" : run.status} label="" />
            {msg(open ? "workflows.asks_you" : `workflows.state_${run.status}`)}
          </span>
          <bdi>{run.workflow}</bdi>
          {run.version !== undefined && <span>{msg("workflows.version", { n: run.version })}</span>}
          <span>{formatRelativeTime(run.startedAt)}</span>
          {run.status !== "paused" && (
            <span className="tabular-nums">{msg(live ? "workflows.so_far" : "workflows.took", { time })}</span>
          )}
        </div>
        {detail?.parent && (
          <button
            type="button"
            className="flex min-w-0 cursor-pointer items-center gap-1 self-start text-xs text-muted-foreground hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring max-lg:min-h-11"
            onClick={() => detail.parent && actions.openRun(detail.parent.id)}
          >
            {msg("workflows.part_of")}
            <bdi className="truncate">{detail.parent.title}</bdi>
          </button>
        )}
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">{body}</div>
      {open && load === "ready" && (
        <QuestionBox
          key={open.name}
          question={open}
          reason={reasons[open.name] ?? ""}
          setReason={(reason) => setReason(open.name, reason)}
          actions={actions}
        />
      )}
      {run.status === "paused" && <PausedBox run={run} onResume={() => actions.resume(run.id)} />}
      <ConfirmDialog
        open={stopping}
        onOpenChange={setStopping}
        variant="danger"
        title={msg("workflows.stop_ask")}
        description={msg("workflows.stop_more", { title: run.title })}
        confirmLabel={msg("workflows.stop")}
        cancelLabel={msg("workflows.keep")}
        onConfirm={() => {
          actions.cancel(run.id);
          setStopping(false);
        }}
      />
    </article>
  );
}

function TouchedLink({ link }: { link: WorkflowLink }) {
  const Mark = link.kind === "pull-request" ? GitPullRequest : LinkSimple;
  return (
    <a
      href={link.url}
      target="_blank"
      rel="noreferrer"
      className="flex min-h-8 items-center gap-2 text-sm hover:underline focus-visible:outline-2 focus-visible:outline-ring max-lg:min-h-11"
    >
      <Mark
        role="img"
        aria-label={msg(`workflows.link_${link.kind}`)}
        className="size-4 shrink-0 text-muted-foreground"
      />
      <bdi className="truncate">{link.title}</bdi>
    </a>
  );
}

function StepBones() {
  return (
    <div className="flex flex-col gap-5 px-4 py-5">
      {["w-40", "w-56", "w-48", "w-32"].map((width) => (
        <div key={width} className="flex items-center gap-2.5">
          <Bone className="size-5 rounded-full!" />
          <Bone className={cn("h-4", width)} />
        </div>
      ))}
    </div>
  );
}
