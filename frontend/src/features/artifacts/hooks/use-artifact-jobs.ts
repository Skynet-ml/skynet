"use client";

import * as React from "react";

import { isActiveStatus } from "@/shared/constants/job-status";

import { listChatJobs, listChatRuns, type ArtifactJob, type ChatRun } from "../lib/api";

/**
 * The Background tab's data (SKY-1069): the chat's artifact jobs and its
 * optimization runs. A chat card talks to the pane through window events,
 * as the artifact tabs do.
 */

export const ARTIFACT_JOB_OPEN_EVENT = "skynet:artifact-job-open";
export const ARTIFACT_JOBS_CHANGED_EVENT = "skynet:artifact-jobs-changed";

// A job or a run changes over minutes; a read every few seconds keeps the tab current.
export const JOBS_POLL_MS = 4000;
// With nothing active a job or a run can still start from another place (an agent turn, another
// browser tab), so the tab reads at a slow pace to show it.
export const JOBS_IDLE_POLL_MS = 30_000;

/** True while a job can still change. */
export function isActiveJob(job: Pick<ArtifactJob, "status">): boolean {
  return job.status === "queued" || job.status === "running";
}

/**
 * True when billing can no longer change a job's cost. A stop ends the job at
 * once, but its cost settles later. A job that ended with no flag counts as
 * final, as on the chat's job card (SKY-1053).
 */
export function isJobCostFinal(job: Pick<ArtifactJob, "status" | "cost_final">): boolean {
  return !isActiveJob(job) && job.cost_final !== false;
}

/** True while the tab must read a job again: it can still run, or billing can still change its cost. */
export function jobCanChange(job: Pick<ArtifactJob, "status" | "cost_final">): boolean {
  return isActiveJob(job) || !isJobCostFinal(job);
}

/** True while a run can still change. */
export function isActiveRun(run: Pick<ChatRun, "status">): boolean {
  return isActiveStatus(run.status);
}

/**
 * Order items for the tab: active items first, then ended items, newest first in each group.
 *
 * Args:
 *   items: The jobs or the runs.
 *   active: True when an item can still change.
 *
 * Returns:
 *   A new, sorted list. No item is removed.
 */
export function orderItems<T extends { created_at: string }>(items: readonly T[], active: (item: T) => boolean): T[] {
  return [...items].sort((a, b) => {
    const rank = Number(active(b)) - Number(active(a));
    return rank !== 0 ? rank : Date.parse(b.created_at) - Date.parse(a.created_at);
  });
}

/**
 * Find the items that ended since the last read.
 *
 * Args:
 *   before: The ids that were active at the last read.
 *   items: The items of this read, with their active state.
 *
 * Returns:
 *   True when an item of `before` is not active now.
 */
export function endedSince(before: ReadonlySet<string>, items: ReadonlyArray<{ id: string; active: boolean }>): boolean {
  return items.some((item) => before.has(item.id) && !item.active);
}

// The panes that listen for a card's Details click, by their root element.
// A card shows the button only when one of them is not under a `hidden` ancestor.
const listeners = new Set<{ root?: React.RefObject<HTMLElement | null> }>();
const subscribers = new Set<() => void>();
const notify = () => subscribers.forEach((f) => f());
// UnifiedWizard hides a visited step with the `hidden` attribute, which no React state reports.
let hiddenWatch: MutationObserver | null = null;
const subscribe = (f: () => void) => {
  subscribers.add(f);
  if (!hiddenWatch && typeof MutationObserver !== "undefined") {
    hiddenWatch = new MutationObserver(notify);
    hiddenWatch.observe(document.body, { attributes: true, attributeFilter: ["hidden"], subtree: true });
  }
  return () => {
    subscribers.delete(f);
    if (subscribers.size === 0) {
      hiddenWatch?.disconnect();
      hiddenWatch = null;
    }
  };
};
const paneOnScreen = () => [...listeners].some((l) => !l.root?.current?.closest("[hidden]"));

/** True while a pane on screen can show a job's details. */
export function useJobsPaneListening(): boolean {
  return React.useSyncExternalStore(subscribe, paneOnScreen, () => false);
}

// A pane on screen sets this while `openArtifactJob` dispatches.
let jobShown = false;

/**
 * Open the Background tab on one job.
 *
 * Args:
 *   jobId: The job to show.
 *
 * Returns:
 *   False when no pane on screen can show it.
 */
export function openArtifactJob(jobId: string): boolean {
  jobShown = false;
  window.dispatchEvent(new CustomEvent<string>(ARTIFACT_JOB_OPEN_EVENT, { detail: jobId }));
  return jobShown;
}

/** Tell the pane that a chat card started or ended a job, so the tab reads the lists again. */
export function refreshArtifactJobs(): void {
  window.dispatchEvent(new Event(ARTIFACT_JOBS_CHANGED_EVENT));
}

export interface ArtifactJobsState {
  /** The chat's jobs, active first, then newest first. */
  jobs: ArtifactJob[];
  /** The chat's runs, active first, then newest first. */
  runs: ChatRun[];
  /** The jobs and runs that can still change. */
  running: number;
  /** An item ended while the tab was not selected. */
  dot: boolean;
  /** Read the lists again. */
  refresh: () => void;
}

/**
 * Hold the chat's jobs and runs, and follow the cards' Details clicks.
 *
 * Args:
 *   conversationId: The chat; null reads nothing.
 *   enabled: False reads nothing and takes no Details click (the setting is off, or a phone).
 *   selected: True while the Background tab shows.
 *   onOpenJob: Called with a job id when a card asks to show the job.
 *   root: The pane's element. Under a `hidden` ancestor the pane takes no Details click.
 *
 * Returns:
 *   The lists, the running count, the end dot and a refresh.
 */
export function useArtifactJobs(
  conversationId: string | null,
  enabled: boolean,
  selected: boolean,
  onOpenJob: (jobId: string) => void,
  root?: React.RefObject<HTMLElement | null>,
): ArtifactJobsState {
  const [jobs, setJobs] = React.useState<ArtifactJob[]>([]);
  const [runs, setRuns] = React.useState<ChatRun[]>([]);
  const [dot, setDot] = React.useState(false);
  const chat = enabled ? conversationId : null;
  // A read sent for the last chat, or before a newer read, must not overwrite the lists.
  const reads = React.useRef(0);
  const activeIds = React.useRef<Set<string>>(new Set());
  const selectedRef = React.useRef(selected);
  React.useEffect(() => {
    selectedRef.current = selected;
    if (selected) setDot(false);
  }, [selected]);

  const refresh = React.useCallback(() => {
    if (!chat) return;
    const sent = ++reads.current;
    void Promise.all([listChatJobs(chat), listChatRuns(chat)]).then(
      ([nextJobs, nextRuns]) => {
        if (sent !== reads.current) return;
        const states = [
          ...nextJobs.map((j) => ({ id: j.id, active: isActiveJob(j) })),
          ...nextRuns.map((r) => ({ id: r.id, active: isActiveRun(r) })),
        ];
        if (!selectedRef.current && endedSince(activeIds.current, states)) setDot(true);
        activeIds.current = new Set(states.filter((s) => s.active).map((s) => s.id));
        setJobs(orderItems(nextJobs, isActiveJob));
        setRuns(orderItems(nextRuns, isActiveRun));
      },
      // A failed read keeps the last lists; the next tick tries again.
      () => {},
    );
  }, [chat]);

  React.useEffect(() => {
    reads.current += 1;
    activeIds.current = new Set();
    setJobs([]);
    setRuns([]);
    setDot(false);
    refresh();
  }, [refresh]);

  const running = jobs.filter(isActiveJob).length + runs.filter(isActiveRun).length;
  const polling = jobs.some(jobCanChange) || runs.some(isActiveRun);
  React.useEffect(() => {
    if (!chat) return;
    const timer = window.setInterval(
      () => {
        // A hidden browser tab reads nothing; it reads again when it shows.
        if (!document.hidden) refresh();
      },
      polling ? JOBS_POLL_MS : JOBS_IDLE_POLL_MS,
    );
    return () => window.clearInterval(timer);
  }, [chat, polling, refresh]);

  React.useEffect(() => {
    if (!chat) return;
    const visible = () => {
      if (!document.hidden) refresh();
    };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener(ARTIFACT_JOBS_CHANGED_EVENT, refresh);
    return () => {
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener(ARTIFACT_JOBS_CHANGED_EVENT, refresh);
    };
  }, [chat, refresh]);

  const onOpenRef = React.useRef(onOpenJob);
  React.useEffect(() => {
    onOpenRef.current = onOpenJob;
  }, [onOpenJob]);
  React.useEffect(() => {
    if (!chat) return;
    const open = (e: Event) => {
      // UnifiedWizard keeps a visited step mounted under `hidden`.
      if (root?.current?.closest("[hidden]")) return;
      jobShown = true;
      onOpenRef.current((e as CustomEvent<string>).detail);
      refresh();
    };
    window.addEventListener(ARTIFACT_JOB_OPEN_EVENT, open);
    const listener = { root };
    listeners.add(listener);
    notify();
    return () => {
      window.removeEventListener(ARTIFACT_JOB_OPEN_EVENT, open);
      listeners.delete(listener);
      notify();
    };
  }, [chat, refresh, root]);

  return { jobs, runs, running, dot, refresh };
}
