"use client";

import * as React from "react";

import { STATUS_DOT_COLOR, STATUS_DOT_FALLBACK, getStatusLabel } from "@/shared/constants/job-status";
import { cancelJob } from "@/shared/lib/api";
import { runHref } from "@/shared/lib/api-route";
import { formatDuration } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  ArrowLeft,
  ArrowSquareOut,
  ChatText,
  CheckCircle,
  CircleNotch,
  DotsThree,
  Globe,
  Hourglass,
  Info,
  Square,
  Warning,
} from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import { isActiveJob, isActiveRun, isJobCostFinal } from "../hooks/use-artifact-jobs";
import {
  ArtifactApiError,
  messageArtifactJob,
  readArtifactJobOutput,
  stopArtifactJob,
  type ArtifactJob,
  type ChatRun,
} from "../lib/api";

type JobStatus = ArtifactJob["status"];

// The end reasons the worker writes (SKY-1053). Another reason shows no line.
const REASONS: Record<string, () => string> = {
  cap_reached: () => msg("artifacts.job.reason.cap_reached"),
  worker_lost: () => msg("artifacts.job.reason.worker_lost"),
  stopped_by_user: () => msg("artifacts.job.reason.stopped_by_user"),
  time_limit: () => msg("artifacts.job.reason.time_limit"),
  exit_code: () => msg("artifacts.job.reason.exit_code"),
  step_limit: () => msg("artifacts.job.reason.step_limit"),
  model_failed: () => msg("artifacts.job.reason.model_failed"),
  budget_needed: () => msg("artifacts.job.reason.budget_needed"),
  no_funds: () => msg("artifacts.job.reason.no_funds"),
  unavailable: () => msg("artifacts.job.reason.unavailable"),
};

const STATUS_LABELS: Record<JobStatus, () => string> = {
  queued: () => msg("artifacts.job.status.queued"),
  running: () => msg("artifacts.job.status.running"),
  completed: () => msg("artifacts.job.status.completed"),
  failed: () => msg("artifacts.job.status.failed"),
  stopped: () => msg("artifacts.job.status.stopped"),
};

// The billing feature's index loads its skeleton stylesheet; every importer of the
// pane would load it too, so the tab formats its one cost figure here.
function formatCost(cents: number): string {
  return new Intl.NumberFormat(getActiveIntlLocale(), { style: "currency", currency: "USD" }).format(cents / 100);
}

/** The label of a job state. */
export function jobStatusLabel(status: JobStatus): string {
  return STATUS_LABELS[status]();
}

/** The line for a job's end reason, or undefined for a reason with no line. */
export function jobReasonLabel(reason: string | null): string | undefined {
  return reason ? REASONS[reason]?.() : undefined;
}

/** The title of a job, or its kind when it has no title. */
export function jobTitle(job: Pick<ArtifactJob, "title" | "kind">): string {
  return job.title || msg(job.kind === "agent" ? "artifacts.job.kind.agent" : "artifacts.job.kind.script");
}

/** The icon of a job state. */
export function JobStatusIcon({ status }: { status: JobStatus }) {
  const cls = "size-4 shrink-0";
  if (status === "running") return <CircleNotch className={`${cls} animate-spin text-muted-foreground`} aria-hidden />;
  if (status === "queued") return <Hourglass className={`${cls} text-muted-foreground`} aria-hidden />;
  if (status === "completed") return <CheckCircle className={`${cls} text-muted-foreground`} aria-hidden />;
  if (status === "stopped") return <Square className={`${cls} text-muted-foreground`} aria-hidden />;
  return <Warning className={`${cls} text-destructive`} aria-hidden />;
}

function elapsed(job: ArtifactJob, now: number): string {
  const end = isActiveJob(job) ? now : Date.parse(job.updated_at);
  return formatDuration(Math.max(0, (end - Date.parse(job.created_at)) / 1000));
}

function counts(progress: ArtifactJob["progress"]): string | null {
  return progress && progress.done != null && progress.total != null
    ? formatMsg("artifacts.job.progress_count", { done: progress.done, total: progress.total })
    : null;
}

function RowMenu({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-xs" aria-label={label} autoTooltip={false}>
          <DotsThree aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">{children}</DropdownMenuContent>
    </DropdownMenu>
  );
}

function MessageForm({ job, onDone }: { job: ArtifactJob; onDone: () => void }) {
  const [text, setText] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const [note, setNote] = React.useState<{ error: boolean; text: string } | null>(null);
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const body = text.trim();
    if (!body) return;
    setSending(true);
    setNote(null);
    messageArtifactJob(job.id, body).then(
      () => {
        setSending(false);
        setText("");
        setNote({ error: false, text: msg("artifacts.jobs_tab.message_sent") });
        onDone();
      },
      (error: unknown) => {
        setSending(false);
        const refused = error instanceof ArtifactApiError && error.code === "artifacts.jobs.not_messageable";
        setNote({
          error: true,
          text: msg(refused ? "artifacts.jobs_tab.not_messageable" : "artifacts.jobs_tab.message_failed"),
        });
      },
    );
  };
  return (
    <form className="flex flex-col gap-1.5" onSubmit={submit}>
      <div className="flex items-center gap-2">
        <input
          dir="auto"
          value={text}
          maxLength={4000}
          aria-label={msg("artifacts.jobs_tab.message_placeholder")}
          placeholder={msg("artifacts.jobs_tab.message_placeholder")}
          className="h-7 min-w-0 flex-1 rounded-md border border-border bg-background px-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          onChange={(e) => setText(e.target.value)}
        />
        <Button type="submit" variant="outline" size="xs" disabled={sending || !text.trim()}>
          {msg("artifacts.jobs_tab.send")}
        </Button>
      </div>
      {note && (
        <p role={note.error ? "alert" : "status"} className={note.error ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
          {note.text}
        </p>
      )}
    </form>
  );
}

function JobRow({
  job,
  now,
  onDetail,
  onChanged,
}: {
  job: ArtifactJob;
  now: number;
  onDetail: (id: string) => void;
  onChanged: () => void;
}) {
  const [messaging, setMessaging] = React.useState(false);
  const [stopFailed, setStopFailed] = React.useState(false);
  const title = jobTitle(job);
  const active = isActiveJob(job);
  const canMessage = job.kind === "agent" && job.status === "running";
  const count = counts(job.progress);
  const stop = () => {
    setStopFailed(false);
    stopArtifactJob(job.id).then(onChanged, () => setStopFailed(true));
  };
  return (
    <li data-job={job.id} className="space-y-1.5 rounded-lg border border-border/60 px-3 py-2">
      <div className="flex items-center gap-2">
        <JobStatusIcon status={job.status} />
        <span dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {title}
        </span>
        <Badge variant="secondary" size="sm">
          {msg(job.kind === "agent" ? "artifacts.jobs_tab.chip.agent" : "artifacts.jobs_tab.chip.script")}
        </Badge>
        {job.network && (
          <Badge variant="meta" size="sm" title={msg("artifacts.job.network")}>
            <Globe aria-hidden />
            <span className="sr-only">{msg("artifacts.job.network")}</span>
          </Badge>
        )}
        <RowMenu label={formatMsg("artifacts.jobs_tab.actions", { title })}>
          <DropdownMenuItem onSelect={() => onDetail(job.id)}>
            <Info aria-hidden />
            {msg("artifacts.jobs_tab.details")}
          </DropdownMenuItem>
          {active && (
            <DropdownMenuItem onSelect={stop}>
              <Square aria-hidden />
              {msg("artifacts.job.stop")}
            </DropdownMenuItem>
          )}
          {canMessage && (
            <DropdownMenuItem onSelect={() => setMessaging(true)}>
              <ChatText aria-hidden />
              {msg("artifacts.jobs_tab.message")}
            </DropdownMenuItem>
          )}
        </RowMenu>
      </div>
      {active && job.progress && (
        <p className="flex min-w-0 gap-2 text-xs text-muted-foreground">
          <span dir="auto" className="min-w-0 flex-1 truncate">
            {job.progress.text}
          </span>
          {count && <span className="shrink-0 tabular-nums">{count}</span>}
        </p>
      )}
      <p className="flex gap-3 text-xs text-muted-foreground">
        <span className="flex-1">{jobStatusLabel(job.status)}</span>
        <span className="tabular-nums" dir="ltr">
          {elapsed(job, now)}
        </span>
        {job.cost_cents !== null && (
          <span className="tabular-nums">
            {formatMsg(isJobCostFinal(job) ? "artifacts.job.cost_final" : "artifacts.job.cost", {
              amount: formatCost(job.cost_cents),
            })}
          </span>
        )}
      </p>
      {stopFailed && (
        <p role="alert" className="text-xs text-destructive">
          {msg("artifacts.job.stop_failed")}
        </p>
      )}
      {messaging && canMessage && <MessageForm job={job} onDone={onChanged} />}
    </li>
  );
}

function RunRow({ run, onChanged }: { run: ChatRun; onChanged: () => void }) {
  const [stopFailed, setStopFailed] = React.useState(false);
  const name = run.name || msg("artifacts.jobs_tab.untitled_run");
  const stop = () => {
    setStopFailed(false);
    cancelJob(run.id).then(onChanged, () => setStopFailed(true));
  };
  return (
    <li data-run={run.id} className="space-y-1 rounded-lg border border-border/60 px-3 py-2">
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          className="size-2 shrink-0 rounded-full"
          style={{ background: STATUS_DOT_COLOR[run.status] ?? STATUS_DOT_FALLBACK }}
        />
        <span dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {name}
        </span>
        <span className="shrink-0 text-xs text-muted-foreground">{getStatusLabel(run.status)}</span>
        <RowMenu label={formatMsg("artifacts.jobs_tab.actions", { title: name })}>
          <DropdownMenuItem asChild>
            <a href={runHref(run.id)}>
              <ArrowSquareOut aria-hidden />
              {msg("artifacts.jobs_tab.open_run")}
            </a>
          </DropdownMenuItem>
          {isActiveRun(run) && (
            <DropdownMenuItem onSelect={stop}>
              <Square aria-hidden />
              {msg("artifacts.jobs_tab.stop_run")}
            </DropdownMenuItem>
          )}
        </RowMenu>
      </div>
      {run.message && (
        <p dir="auto" className="truncate text-xs text-muted-foreground">
          {run.message}
        </p>
      )}
      {stopFailed && (
        <p role="alert" className="text-xs text-destructive">
          {msg("artifacts.jobs_tab.stop_run_failed")}
        </p>
      )}
    </li>
  );
}

interface OutputState {
  text: string;
  next: number;
  total: number;
  dropped: boolean;
}

/**
 * Read a job's output from the start and then on, while the job runs.
 *
 * Args:
 *   jobId: The job.
 *   active: True while the job can still write output.
 *
 * Returns:
 *   The output so far, or null before the first read; and a read of the next piece.
 */
function useJobOutput(jobId: string, active: boolean): [OutputState | null, () => void] {
  const [output, setOutput] = React.useState<OutputState | null>(null);
  const next = React.useRef(0);
  const busy = React.useRef(false);
  // A read asked while another read runs; it runs when that read ends.
  const again = React.useRef(false);
  // The newest read, so a waiting read asks for the job shown now, not the one that started the last read.
  const latest = React.useRef<() => void>(() => {});
  const read = React.useCallback(() => {
    const readNext = () => {
      if (busy.current) {
        again.current = true;
        return;
      }
      busy.current = true;
      again.current = false;
      const asked = next.current;
      const done = () => {
        busy.current = false;
        if (again.current) latest.current();
      };
      readArtifactJobOutput(jobId, asked).then((piece) => {
        next.current = piece.next_offset;
        // The job keeps only a tail: a later start than asked means the part between is gone.
        const gap = piece.offset > asked;
        setOutput((prev) => ({
          text: gap || !prev ? piece.text : prev.text + piece.text,
          next: piece.next_offset,
          total: piece.total,
          dropped: (prev?.dropped ?? false) || gap,
        }));
        done();
      }, done);
    };
    readNext();
  }, [jobId]);
  React.useEffect(() => {
    latest.current = read;
  }, [read]);
  React.useEffect(() => {
    next.current = 0;
    setOutput(null);
    read();
  }, [read]);
  const wasActive = React.useRef(active);
  React.useEffect(() => {
    // The job wrote its last lines between the last poll and its end: read them once.
    if (wasActive.current && !active) read();
    wasActive.current = active;
  }, [active, read]);
  React.useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) read();
    }, 4000);
    return () => window.clearInterval(timer);
  }, [active, read]);
  return [output, read];
}

function JobDetail({ job, onBack }: { job: ArtifactJob; onBack: () => void }) {
  const active = isActiveJob(job);
  const [output, readMore] = useJobOutput(job.id, active);
  const reason = jobReasonLabel(job.reason);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 p-3">
      <div className="flex items-center gap-2">
        <Button variant="ghost" size="icon-xs" aria-label={msg("artifacts.jobs_tab.back")} onClick={onBack}>
          <ArrowLeft className="rtl:-scale-x-100" aria-hidden />
        </Button>
        <JobStatusIcon status={job.status} />
        <h3 dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {jobTitle(job)}
        </h3>
        <Badge variant="secondary" size="sm" role="status">
          {jobStatusLabel(job.status)}
        </Badge>
      </div>
      {reason && <p className="text-xs text-muted-foreground">{reason}</p>}
      {job.summary && (
        <p dir="auto" className="whitespace-pre-wrap text-xs text-foreground/80">
          {job.summary}
        </p>
      )}
      <h4 className="text-xs font-medium text-muted-foreground">{msg("artifacts.jobs_tab.output")}</h4>
      {output?.dropped && (
        <p role="note" className="text-xs text-muted-foreground">
          {msg("artifacts.jobs_tab.output_dropped")}
        </p>
      )}
      <pre
        dir="ltr"
        className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted px-3 py-2 text-start font-mono text-xs text-foreground"
      >
        {output && output.text ? output.text : msg("artifacts.jobs_tab.output_empty")}
      </pre>
      {output && output.next < output.total && (
        <Button variant="outline" size="xs" className="self-start" onClick={readMore}>
          {msg("artifacts.jobs_tab.load_more")}
        </Button>
      )}
    </div>
  );
}

/**
 * Read the clock every second while a job runs, so its elapsed time counts up.
 *
 * Args:
 *   ticking: True while a job runs.
 *
 * Returns:
 *   The time of the last tick, in milliseconds.
 */
function useNow(ticking: boolean): number {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    if (!ticking) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ticking]);
  return now;
}

/**
 * The Background tab (SKY-1069): the chat's artifact jobs and its
 * optimization runs, each in its own section with its own actions. A job's
 * details show its state, its end reason, its summary and its output.
 */
export function JobsTab({
  jobs,
  runs,
  detailId,
  onDetail,
  onChanged,
}: {
  jobs: readonly ArtifactJob[];
  runs: readonly ChatRun[];
  /** The job whose details show, or null for the lists. */
  detailId: string | null;
  onDetail: (jobId: string | null) => void;
  /** A job or a run changed here, so the lists read again. */
  onChanged: () => void;
}) {
  const now = useNow(jobs.some(isActiveJob));
  const detail = detailId ? jobs.find((j) => j.id === detailId) : undefined;
  if (detail) return <JobDetail key={detail.id} job={detail} onBack={() => onDetail(null)} />;
  return (
    <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-3">
      {jobs.length > 0 && (
        <section aria-labelledby="artifact-jobs-heading" className="space-y-2">
          <h3 id="artifact-jobs-heading" className="text-xs font-medium text-muted-foreground">
            {msg("artifacts.jobs_tab.jobs")}
          </h3>
          <ul className="space-y-2">
            {jobs.map((job) => (
              <JobRow key={job.id} job={job} now={now} onDetail={onDetail} onChanged={onChanged} />
            ))}
          </ul>
        </section>
      )}
      {runs.length > 0 && (
        <section aria-labelledby="artifact-runs-heading" className="space-y-2">
          <h3 id="artifact-runs-heading" className="text-xs font-medium text-muted-foreground">
            {msg("artifacts.jobs_tab.runs")}
          </h3>
          <ul className="space-y-2">
            {runs.map((run) => (
              <RunRow key={run.id} run={run} onChanged={onChanged} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
