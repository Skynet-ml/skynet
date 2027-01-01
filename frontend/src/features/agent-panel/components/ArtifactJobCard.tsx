"use client";

import * as React from "react";

import {
  JobStatusIcon,
  getArtifactJob,
  jobReasonLabel,
  jobStatusLabel,
  jobTitle,
  openArtifactJob,
  refreshArtifactJobs,
  stopArtifactJob,
  useJobsPaneListening,
} from "@/features/artifacts";
import { formatCentsUsd } from "@/features/billing";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import { Globe, Info, Square } from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";

import { artifactJob, isActiveJob, isLostJob, jobCanChange, type ArtifactJobView } from "../lib/tool-results";

import { ToolCallRow } from "./ToolCallRow";

// A job runs for minutes to hours; a read every few seconds keeps its card current.
const POLL_MS = 4000;

/**
 * Keep a job current: read it again every few seconds while it can still change.
 * A stop ends the job at once, but its box and its cost settle later, so the
 * card reads on until the cost is final.
 *
 * Args:
 *   initial: The job as the tool call returned it.
 *
 * Returns:
 *   The latest job, true when the job is gone for good, and a setter for the answer of a stop.
 */
function useLiveJob(initial: ArtifactJobView): [ArtifactJobView, boolean, (job: ArtifactJobView) => void] {
  const [job, setJob] = React.useState(initial);
  const [lost, setLost] = React.useState(false);
  // A read sent before a stop can answer after it; its older state must not show "running" again.
  const writes = React.useRef(0);
  const polling = jobCanChange(job) && !lost;
  React.useEffect(() => {
    if (!polling) return;
    let gone = false;
    const read = () => {
      // A hidden tab reads nothing; the next visible tick catches up.
      if (document.hidden) return;
      const sent = writes.current;
      getArtifactJob(initial.id).then(
        (fresh) => {
          const next = artifactJob(fresh);
          if (!gone && next && sent === writes.current) setJob(next);
        },
        (error: unknown) => {
          // A deleted job or a lost access never comes back; stop asking. Other errors try again.
          if (!isLostJob(error)) return;
          window.clearInterval(timer);
          if (!gone) setLost(true);
        },
      );
    };
    const timer = window.setInterval(read, POLL_MS);
    read();
    return () => {
      gone = true;
      window.clearInterval(timer);
    };
  }, [polling, initial.id]);
  const write = React.useCallback((next: ArtifactJobView) => {
    writes.current += 1;
    setJob(next);
  }, []);
  return [job, lost, write];
}

function JobBody({ initial }: { initial: ArtifactJobView }) {
  const [job, lost, setJob] = useLiveJob(initial);
  const [stopping, setStopping] = React.useState(false);
  const [stopFailed, setStopFailed] = React.useState(false);
  const paneListens = useJobsPaneListening();
  // A started job goes into the pane's Background tab at once, not at the pane's next read. A chat
  // with many ended cards must not send a read for each card when it loads, so the mount reads only
  // for an active job; after the mount each status change reads.
  const seenStatus = React.useRef<string | null>(null);
  React.useEffect(() => {
    const first = seenStatus.current === null;
    seenStatus.current = job.status;
    if (!first || isActiveJob(job.status)) refreshArtifactJobs();
  }, [job.status]);
  // A lost job has no state to show and nothing to stop.
  const active = isActiveJob(job.status) && !lost;
  const title = jobTitle(job);
  const reason = jobReasonLabel(job.reason);
  const progress = job.progress;
  const counts =
    progress && progress.done !== null && progress.total !== null
      ? formatMsg("artifacts.job.progress_count", { done: progress.done, total: progress.total })
      : null;

  const stop = () => {
    setStopping(true);
    setStopFailed(false);
    stopArtifactJob(job.id).then(
      (fresh) => {
        const next = artifactJob(fresh);
        if (next) setJob(next);
        setStopping(false);
      },
      () => {
        setStopFailed(true);
        setStopping(false);
      },
    );
  };

  return (
    <div className="w-full space-y-2 rounded-xl border border-border bg-card px-3 py-2 text-start">
      <div className="flex items-center gap-2">
        {!lost && <JobStatusIcon status={job.status} />}
        <span dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {title}
        </span>
        {job.network && (
          <Badge variant="meta" size="sm">
            <Globe aria-hidden />
            {msg("artifacts.job.network")}
          </Badge>
        )}
        {!lost && (
          <Badge variant="secondary" size="sm" role="status">
            {jobStatusLabel(job.status)}
          </Badge>
        )}
      </div>
      {active && progress && (
        <p className="flex min-w-0 gap-2 text-xs text-muted-foreground">
          <span dir="auto" className="min-w-0 flex-1 truncate">
            {progress.text}
          </span>
          {counts && <span className="shrink-0 tabular-nums">{counts}</span>}
        </p>
      )}
      {reason && <p className="text-xs text-muted-foreground">{reason}</p>}
      {!active && job.summary && (
        <p dir="auto" className="line-clamp-3 whitespace-pre-wrap text-xs text-foreground/70">
          {job.summary}
        </p>
      )}
      <div className="flex items-center gap-2">
        <span className="flex-1 text-xs text-muted-foreground">
          {job.costCents !== null &&
            formatMsg(active || !job.costFinal ? "artifacts.job.cost" : "artifacts.job.cost_final", {
              amount: formatCentsUsd(job.costCents, getActiveIntlLocale()),
            })}
        </span>
        {paneListens && !lost && (
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            className="text-muted-foreground hover:text-foreground"
            onClick={() => openArtifactJob(job.id)}
            aria-label={msg("artifacts.jobs_tab.details")}
          >
            <Info aria-hidden />
          </Button>
        )}
        {active && (
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            className="text-muted-foreground hover:text-foreground"
            disabled={stopping}
            onClick={stop}
            aria-label={msg("artifacts.job.stop")}
          >
            <Square aria-hidden />
          </Button>
        )}
      </div>
      {stopFailed && (
        <p role="alert" className="text-xs text-destructive">
          {msg("artifacts.job.stop_failed")}
        </p>
      )}
    </div>
  );
}

/**
 * The chat card of an artifact's background job (SKY-1053): its state, its
 * last progress line, its cost so far and a Stop button while it can run.
 * A ``job_start`` call shows it live; the job's end notice shows its end state.
 * A result that is not a job (a refusal, an error) shows the plain step row.
 */
export function ArtifactJobCard({ call }: { call: AgentToolCall }) {
  const job = call.status === "done" ? artifactJob((call.payload ?? {}).result) : null;
  if (!job) return <ToolCallRow call={call} />;
  return (
    <>
      <ToolCallRow call={call} />
      <JobBody key={job.id} initial={job} />
    </>
  );
}
