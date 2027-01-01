"use client";

import * as React from "react";

import { isActiveStatus } from "@/shared/constants/job-status";

import { listChatJobs, listChatRuns, type ArtifactJob, type ChatRun } from "../lib/api";

/**
 * The Background tab's data (SKY-1069): the chat's artifact jobs and its
 * optimization runs. A chat card talks to the pane through window events,
 * as the artifact tabs do.
 */

const ARTIFACT_JOB_OPEN_EVENT = "skynet:artifact-job-open";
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
function jobCanChange(job: Pick<ArtifactJob, "status" | "cost_final">): boolean {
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

/** One row of the Tasks or Optimizations tab (SKY-1154): a background job or an optimization run. */
export type TaskItem = { kind: "job"; id: string; job: ArtifactJob } | { kind: "run"; id: string; run: ChatRun };

/** Which kinds a tab shows: the Tasks tab the jobs, the Optimizations tab the runs. */
export type TaskFilter = "optimizations" | "jobs";

/** How the Tasks and Optimizations tabs order their rows. */
export type TaskSort = "active" | "newest" | "oldest" | "cost";

export const TASK_SORTS: readonly TaskSort[] = ["active", "newest", "oldest", "cost"];

// The sort is a per-browser choice; no other device needs it.
export const TASK_SORT_KEY = "skynet:tasks-sort";

const taskCreated = (item: TaskItem) => Date.parse(item.kind === "job" ? item.job.created_at : item.run.created_at);
const taskActive = (item: TaskItem) => (item.kind === "job" ? isActiveJob(item.job) : isActiveRun(item.run));
// The runs list carries no cost, so a run sorts with the jobs of unknown cost.
const taskCost = (item: TaskItem) => (item.kind === "job" ? item.job.cost_cents : null);

/**
 * Mix the chat's jobs and runs into one list of rows.
 *
 * Args:
 *   jobs: The chat's jobs.
 *   runs: The chat's runs.
 *
 * Returns:
 *   One row for each job and each run, in no set order.
 */
export function taskItems(jobs: readonly ArtifactJob[], runs: readonly ChatRun[]): TaskItem[] {
  return [
    ...jobs.map((job): TaskItem => ({ kind: "job", id: job.id, job })),
    ...runs.map((run): TaskItem => ({ kind: "run", id: run.id, run })),
  ];
}

/**
 * Keep the rows of the kinds that the filter shows.
 *
 * Args:
 *   items: The rows.
 *   filter: The kinds to show.
 *
 * Returns:
 *   A new list with the rows of those kinds.
 */
export function filterTasks(items: readonly TaskItem[], filter: TaskFilter): TaskItem[] {
  const kind = filter === "jobs" ? "job" : "run";
  return items.filter((item) => item.kind === kind);
}

/**
 * Order the rows of the Tasks or Optimizations tab.
 *
 * Args:
 *   items: The rows.
 *   sort: Active first (then newest), newest, oldest, or highest cost (unknown cost last, then newest).
 *
 * Returns:
 *   A new, sorted list. No row is removed.
 */
export function sortTasks(items: readonly TaskItem[], sort: TaskSort): TaskItem[] {
  const newest = (a: TaskItem, b: TaskItem) => taskCreated(b) - taskCreated(a);
  return [...items].sort((a, b) => {
    if (sort === "oldest") return -newest(a, b);
    if (sort === "active") return Number(taskActive(b)) - Number(taskActive(a)) || newest(a, b);
    if (sort === "cost") {
      const ca = taskCost(a);
      const cb = taskCost(b);
      if (ca !== cb) return ca === null ? 1 : cb === null ? -1 : cb - ca;
    }
    return newest(a, b);
  });
}

// A sort chosen while storage is blocked (private mode, a strict policy) lasts for this page only.
let unsavedSort: TaskSort | null = null;
const sortSubscribers = new Set<() => void>();
const subscribeSort = (f: () => void) => {
  sortSubscribers.add(f);
  return () => sortSubscribers.delete(f);
};

function readTaskSort(): TaskSort {
  if (unsavedSort) return unsavedSort;
  try {
    const saved = window.localStorage.getItem(TASK_SORT_KEY);
    return TASK_SORTS.find((s) => s === saved) ?? "active";
  } catch {
    return "active";
  }
}

function saveTaskSort(sort: TaskSort): void {
  try {
    window.localStorage.setItem(TASK_SORT_KEY, sort);
    unsavedSort = null;
  } catch {
    unsavedSort = sort;
  }
  sortSubscribers.forEach((f) => f());
}

/**
 * Hold the sort that the Tasks and Optimizations tabs share, saved for this browser.
 *
 * Returns:
 *   The sort (Active first until the browser saves another) and its setter, which saves it.
 */
export function useTaskSort(): [TaskSort, (sort: TaskSort) => void] {
  // The server render has no storage, so it uses the default order.
  const sort = React.useSyncExternalStore(subscribeSort, readTaskSort, () => "active" as const);
  return [sort, saveTaskSort];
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
  /** A job ended while the Tasks tab was not selected. */
  jobsDot: boolean;
  /** A run ended while the Optimizations tab was not selected. */
  runsDot: boolean;
  /** A read of this chat's lists succeeded, so empty lists mean no tasks. */
  loaded: boolean;
  /** The last read failed. */
  error: boolean;
  /** Read the lists again. */
  refresh: () => void;
}

/**
 * Hold the chat's jobs and runs, and follow the cards' Details clicks.
 *
 * Args:
 *   conversationId: The chat; null reads nothing.
 *   enabled: False reads nothing and takes no Details click (the setting is off, or a phone).
 *   shown: The kind whose tab shows: "jobs" for the Tasks tab, "runs" for the Optimizations tab.
 *   onOpenJob: Called with a job id when a card asks to show the job.
 *   root: The pane's element. Under a `hidden` ancestor the pane takes no Details click.
 *   open: False while the host closes the pane. Only the pane shows the lists, so they are not polled then.
 *     A card's news is still read: a job that starts and ends meanwhile gets its dot.
 *
 * Returns:
 *   The lists, the end dot of each tab and a refresh.
 */
export function useArtifactJobs(
  conversationId: string | null,
  enabled: boolean,
  shown: "jobs" | "runs" | null,
  onOpenJob: (jobId: string) => void,
  root?: React.RefObject<HTMLElement | null>,
  open = true,
): ArtifactJobsState {
  const [jobs, setJobs] = React.useState<ArtifactJob[]>([]);
  const [runs, setRuns] = React.useState<ChatRun[]>([]);
  const [jobsDot, setJobsDot] = React.useState(false);
  const [runsDot, setRunsDot] = React.useState(false);
  const [loaded, setLoaded] = React.useState(false);
  const [error, setError] = React.useState(false);
  const chat = enabled ? conversationId : null;
  // A read sent for the last chat, or before a newer read, must not overwrite the lists.
  const reads = React.useRef(0);
  const activeIds = React.useRef<Set<string>>(new Set());
  const shownRef = React.useRef(shown);
  React.useEffect(() => {
    shownRef.current = shown;
    if (shown === "jobs") setJobsDot(false);
    if (shown === "runs") setRunsDot(false);
  }, [shown]);

  const refresh = React.useCallback(() => {
    if (!chat) return;
    const sent = ++reads.current;
    void Promise.all([listChatJobs(chat), listChatRuns(chat)]).then(
      ([nextJobs, nextRuns]) => {
        if (sent !== reads.current) return;
        const jobStates = nextJobs.map((j) => ({ id: j.id, active: isActiveJob(j) }));
        const runStates = nextRuns.map((r) => ({ id: r.id, active: isActiveRun(r) }));
        // Each dot marks the tab that lists the item, and only that tab clears it.
        if (shownRef.current !== "jobs" && endedSince(activeIds.current, jobStates)) setJobsDot(true);
        if (shownRef.current !== "runs" && endedSince(activeIds.current, runStates)) setRunsDot(true);
        const states = [...jobStates, ...runStates];
        activeIds.current = new Set(states.filter((s) => s.active).map((s) => s.id));
        setJobs(orderItems(nextJobs, isActiveJob));
        setRuns(orderItems(nextRuns, isActiveRun));
        setLoaded(true);
        setError(false);
      },
      // A failed read keeps the last lists; the next tick tries again.
      () => {
        if (sent === reads.current) setError(true);
      },
    );
  }, [chat]);

  React.useEffect(() => {
    reads.current += 1;
    activeIds.current = new Set();
    setJobs([]);
    setRuns([]);
    setJobsDot(false);
    setRunsDot(false);
    setLoaded(false);
    setError(false);
    refresh();
  }, [refresh]);

  const polling = jobs.some(jobCanChange) || runs.some(isActiveRun);
  React.useEffect(() => {
    if (!chat || !open) return;
    const timer = window.setInterval(
      () => {
        // A hidden browser tab reads nothing; it reads again when it shows.
        if (!document.hidden) refresh();
      },
      polling ? JOBS_POLL_MS : JOBS_IDLE_POLL_MS,
    );
    return () => window.clearInterval(timer);
  }, [chat, open, polling, refresh]);

  const wasOpen = React.useRef(open);
  React.useEffect(() => {
    if (open && !wasOpen.current) refresh();
    wasOpen.current = open;
  }, [open, refresh]);

  React.useEffect(() => {
    if (!chat) return;
    const visible = () => {
      if (open && !document.hidden) refresh();
    };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener(ARTIFACT_JOBS_CHANGED_EVENT, refresh);
    return () => {
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener(ARTIFACT_JOBS_CHANGED_EVENT, refresh);
    };
  }, [chat, open, refresh]);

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

  // With no chat there is nothing to read, so the empty lists are final.
  return { jobs, runs, jobsDot, runsDot, loaded: loaded || chat === null, error, refresh };
}
