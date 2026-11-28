import type { RunFolder, SidebarJobItem } from "@/shared/lib/api";
import { isActiveStatus } from "@/shared/constants/job-status";
import { allLoaded, appendRuns, runKey, type SourceTotals } from "./merge-runs";
import type { SidebarMode } from "./use-sidebar-mode";

type ActivityWindow = "all" | "7" | "30" | "90";
type StatusFilter = "all" | "active" | "success" | "stopped";
/** Runs of a continuous plan (automations) against one-off runs. */
type AutomationFilter = "all" | "automated" | "manual";
/** Runs the caller owns against runs others shared with them. */
export type OwnerFilter = "all" | "mine" | "shared";
type GroupBy = "folder" | "none";
export type SortBy = "recent" | "name";

/** How the sidebar filters, groups and sorts its runs. */
export interface RunView {
  owner: OwnerFilter;
  activity: ActivityWindow;
  status: StatusFilter;
  automation: AutomationFilter;
  group: GroupBy;
  sort: SortBy;
}

export const DEFAULT_RUN_VIEW: RunView = {
  owner: "all",
  activity: "all",
  status: "all",
  automation: "all",
  group: "folder",
  sort: "recent",
};

const VIEW_OPTIONS: { [K in keyof RunView]: ReadonlyArray<RunView[K]> } = {
  owner: ["all", "mine", "shared"],
  activity: ["all", "7", "30", "90"],
  status: ["all", "active", "success", "stopped"],
  automation: ["all", "automated", "manual"],
  group: ["folder", "none"],
  sort: ["recent", "name"],
};

/** Rebuild a view from stored JSON, dropping anything unknown. */
export function parseRunView(raw: string | null): RunView {
  if (!raw) return DEFAULT_RUN_VIEW;
  try {
    const parsed = JSON.parse(raw) as Partial<Record<keyof RunView, unknown>>;
    const view = { ...DEFAULT_RUN_VIEW };
    for (const key of Object.keys(VIEW_OPTIONS) as Array<keyof RunView>) {
      const value = parsed[key];
      if ((VIEW_OPTIONS[key] as readonly unknown[]).includes(value)) {
        (view as Record<keyof RunView, unknown>)[key] = value;
      }
    }
    return view;
  } catch {
    return DEFAULT_RUN_VIEW;
  }
}

/** True when any filter (not grouping or sorting) narrows the list. */
export function isFiltered(view: RunView): boolean {
  return (
    view.owner !== "all" ||
    view.activity !== "all" ||
    view.status !== "all" ||
    view.automation !== "all"
  );
}

/** The time a run was created, in ms; 0 when it is missing or bad. */
function createdAt(job: SidebarJobItem): number {
  return Date.parse(job.created_at ?? "") || 0;
}

/**
 * Merge the owned and the shared run lists into the one list the sidebar shows.
 *
 * Each list pages on its own. A row older than the last loaded row of a list
 * with more pages waits: that list's next page can hold newer rows, and they
 * would show above it. So a later page only adds rows below the shown ones.
 * Pinned and active rows never wait: the sidebar shows them above all dated
 * rows, so no later page can put a row above them.
 *
 * Args:
 *   lists: The caller's own runs, and the runs others shared with the caller.
 *   more: For each list, whether the server has more pages of it.
 *
 * Returns:
 *   The merged runs, newest first, and the keys of the shared runs that are
 *   not also in the owned list.
 */
export function mergeRunLists(
  lists: { mine: SidebarJobItem[]; shared: SidebarJobItem[] },
  more: { mine: boolean; shared: boolean } = { mine: false, shared: false },
): { jobs: SidebarJobItem[]; sharedKeys: Set<string> } {
  const mineKeys = new Set(lists.mine.map(runKey));
  const sharedKeys = new Set(lists.shared.map(runKey).filter((key) => !mineKeys.has(key)));
  const shared = lists.shared.filter((job) => sharedKeys.has(runKey(job)));
  let cutoff = -Infinity;
  for (const list of ["mine", "shared"] as const) {
    if (!more[list] || lists[list].length === 0) continue;
    cutoff = Math.max(cutoff, Math.min(...lists[list].map(createdAt)));
  }
  const jobs = [...lists.mine, ...shared]
    .filter((job) => job.pinned || isActiveStatus(job.status) || createdAt(job) >= cutoff)
    .sort((a, b) => createdAt(b) - createdAt(a));
  return { jobs, sharedKeys };
}

/**
 * Pick the run lists a poll reads: only the lists the owner filter shows.
 *
 * Args:
 *   owner: The view's owner filter.
 *   ownActive: Whether one of the caller's own runs is active. The Dashboard
 *     badge counts those runs, so the owned list stays live while one runs.
 *
 * Returns:
 *   Whether to read the owned list and the shared list.
 */
export function pollLists(owner: OwnerFilter, ownActive: boolean): { mine: boolean; shared: boolean } {
  return { mine: owner !== "shared" || ownActive, shared: owner !== "mine" };
}

/**
 * Decide whether the sidebar keeps the live runs stream open.
 *
 * A list that the polls skip holds stale rows, so its active runs must not
 * keep the stream open.
 *
 * Args:
 *   owner: The view's owner filter.
 *   ownActive: Whether one of the caller's own runs is active.
 *   sharedActive: Whether a row in the shared list is active.
 *
 * Returns:
 *   True when a polled list holds an active run.
 */
export function streamActive(owner: OwnerFilter, ownActive: boolean, sharedActive: boolean): boolean {
  return ownActive || (pollLists(owner, ownActive).shared && sharedActive);
}

/**
 * Pick the run lists the sidebar pages: the lists the owner filter shows that have more pages.
 *
 * A hidden list must not page, and its unloaded pages must not hold back
 * the shown rows in `mergeRunLists`.
 *
 * Args:
 *   owner: The view's owner filter.
 *   done: For each list, whether every page of it is loaded.
 *
 * Returns:
 *   For each list, whether to page it.
 */
export function pagedLists(
  owner: OwnerFilter,
  done: { mine: boolean; shared: boolean },
): { mine: boolean; shared: boolean } {
  const shown = pollLists(owner, false);
  return { mine: shown.mine && !done.mine, shared: shown.shared && !done.shared };
}

/**
 * Add the pages that landed to the run lists.
 *
 * Args:
 *   prev: The loaded runs of each list.
 *   pending: The lists that asked for a page, in the order of `pages`.
 *   pages: Each list's page, or null when its request failed.
 *
 * Returns:
 *   The new lists and, for each list that got a page, whether it is fully
 *   loaded. Null when no page landed: new state would restart the scroll
 *   observer, which would ask for the failed pages again at once.
 */
export function landPages<R extends SidebarJobItem>(
  prev: Record<"mine" | "shared", R[]>,
  pending: ReadonlyArray<"mine" | "shared">,
  pages: ReadonlyArray<{ items: R[]; totals: SourceTotals } | null>,
): { lists: Record<"mine" | "shared", R[]>; done: Partial<Record<"mine" | "shared", boolean>> } | null {
  if (!pages.some(Boolean)) return null;
  const lists = { ...prev };
  const done: Partial<Record<"mine" | "shared", boolean>> = {};
  pending.forEach((list, i) => {
    const page = pages[i];
    if (!page) return;
    // Dedupe in case a new job was inserted above the offset between
    // the previous fetch and this one.
    lists[list] = appendRuns(prev[list], page.items);
    done[list] = allLoaded(lists[list], page.totals);
  });
  return { lists, done };
}

/**
 * Remove one run from the owned list.
 *
 * Only local rows offer delete, so the deleted row is an owned local run.
 *
 * Args:
 *   lists: The loaded run lists.
 *   optimizationId: The deleted run's id.
 *
 * Returns:
 *   The lists without that run.
 */
export function removeRun<R extends SidebarJobItem>(
  lists: Record<"mine" | "shared", R[]>,
  optimizationId: string,
): Record<"mine" | "shared", R[]> {
  return { mine: lists.mine.filter((j) => runKey(j) !== `local:${optimizationId}`), shared: lists.shared };
}

/**
 * Drop the poll results for the lists that a loadMore page grew while the poll was in flight.
 *
 * The poll asked for the rows loaded when it started, so its result for a
 * list that grew would remove the new page. The next poll reads that list
 * again at its new depth.
 *
 * Args:
 *   results: The poll's result for each list, or null for a list it skipped.
 *   started: For each list, the count of landed loadMore pages when the poll started.
 *   now: For each list, the count of landed loadMore pages now.
 *
 * Returns:
 *   The results, with null for each list that grew.
 */
export function freshPolls<T>(
  results: Record<"mine" | "shared", T | null>,
  started: Record<"mine" | "shared", number>,
  now: Record<"mine" | "shared", number>,
): Record<"mine" | "shared", T | null> {
  return {
    mine: started.mine === now.mine ? results.mine : null,
    shared: started.shared === now.shared ? results.shared : null,
  };
}

/**
 * Pick the run lists a new owner filter shows that the polls under the old one skipped.
 *
 * Args:
 *   was: The old owner filter.
 *   owner: The new owner filter.
 *   ownActive: Whether one of the caller's own runs is active.
 *
 * Returns:
 *   The lists to read at once, as they can be one poll interval old, or null
 *   when the polls already kept every shown list live.
 */
export function newlyShownLists(
  was: OwnerFilter,
  owner: OwnerFilter,
  ownActive: boolean,
): { mine: boolean; shared: boolean } | null {
  const before = pollLists(was, ownActive);
  const now = pollLists(owner, ownActive);
  const read = { mine: now.mine && !before.mine, shared: now.shared && !before.shared };
  return read.mine || read.shared ? read : null;
}

/**
 * Keep the runs the owner filter shows.
 *
 * Args:
 *   jobs: The merged runs.
 *   sharedKeys: The keys of the shared runs, from {@link mergeRunLists}.
 *   owner: The view's owner filter.
 *
 * Returns:
 *   All runs, only the caller's own, or only the shared ones.
 */
export function filterByOwner(
  jobs: SidebarJobItem[],
  sharedKeys: ReadonlySet<string>,
  owner: OwnerFilter,
): SidebarJobItem[] {
  if (owner === "all") return jobs;
  return jobs.filter((job) => sharedKeys.has(runKey(job)) === (owner === "shared"));
}

/** Display name a run row shows, also used to sort by name. */
function runDisplayName(job: SidebarJobItem): string {
  return (
    job.name ||
    [job.module_name, job.optimizer_name].filter(Boolean).join(" · ") ||
    job.optimization_id.slice(0, 8)
  );
}

function matchesStatus(status: string, filter: StatusFilter): boolean {
  if (filter === "all") return true;
  if (filter === "active") return isActiveStatus(status);
  if (filter === "success") return status === "success";
  return status === "failed" || status === "cancelled" || status === "paused";
}

/** Apply the view's filters and sort to a list of runs. */
export function applyRunView(
  jobs: SidebarJobItem[],
  view: RunView,
  now: number = Date.now(),
): SidebarJobItem[] {
  const cutoff = view.activity === "all" ? null : now - Number(view.activity) * 86_400_000;
  const kept = jobs.filter((job) => {
    if (!matchesStatus(job.status, view.status)) return false;
    if (view.automation !== "all" && !!job.automated !== (view.automation === "automated")) {
      return false;
    }
    if (cutoff !== null) {
      const created = Date.parse(job.created_at ?? "");
      if (Number.isNaN(created) || created < cutoff) return false;
    }
    return true;
  });
  if (view.sort === "name") {
    kept.sort((a, b) => runDisplayName(a).localeCompare(runDisplayName(b)));
  }
  return kept;
}

/** Order sibling folders: by name, or most recently changed first. */
export function sortFolders(folders: RunFolder[], sort: SortBy): RunFolder[] {
  const copy = [...folders];
  if (sort === "name") return copy.sort((a, b) => a.name.localeCompare(b.name));
  return copy.sort(
    (a, b) =>
      (Date.parse(b.updated_at ?? b.created_at ?? "") || 0) -
      (Date.parse(a.updated_at ?? a.created_at ?? "") || 0),
  );
}

/** What the sidebar does to show the folder that a `?folder=<id>` link names. */
export interface FolderLinkPlan {
  /** The folder and every ancestor, to expand. */
  open: string[];
  /** The view with an owner filter that would hide the folder cleared. */
  view: RunView;
  /** The folder lives in the run list, so the sidebar shows Optimizations. */
  mode: SidebarMode;
}

/**
 * Plan how the sidebar shows a linked folder.
 *
 * Args:
 *   folders: The folders the caller can see.
 *   folderId: The folder the link names.
 *   sessionUser: The caller's lowercase identity.
 *   view: The current run view.
 *
 * Returns:
 *   The plan, or null while the folder is not loaded.
 */
export function folderLinkPlan(
  folders: RunFolder[],
  folderId: string,
  sessionUser: string,
  view: RunView,
): FolderLinkPlan | null {
  const byId = new Map(folders.map((f) => [f.id, f]));
  const target = byId.get(folderId);
  if (!target) return null;
  const open: string[] = [];
  let cursor: RunFolder | undefined = target;
  let root = target;
  while (cursor) {
    open.push(cursor.id);
    root = cursor;
    cursor = cursor.parent_id ? byId.get(cursor.parent_id) : undefined;
  }
  const owned = root.owner.toLowerCase() === sessionUser;
  const hidden = view.owner !== "all" && (view.owner === "mine") !== owned;
  return { open, view: hidden ? { ...view, owner: "all" } : view, mode: "optimizations" };
}
