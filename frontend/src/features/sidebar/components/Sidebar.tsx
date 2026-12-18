"use client";

import { CountBadge, CountPill } from "@/shared/ui/count-badge";
import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { motion, AnimatePresence } from "motion/react";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  PaperPlaneTilt,
  Trash,
  DotsThree,
  ShareNetwork,
  PencilSimple,
  PushPin,
  Repeat,
  Pause,
  Copy,
  ArrowCounterClockwise,
  Play,
  XCircle,
} from "@/shared/ui/icons";
import {
  SIDEBAR_RUNS_LAYOUT_KEY,
  SidebarMoreSkeleton,
  SidebarRunsSkeleton,
  sidebarRunGroups,
} from "./SidebarMoreSkeleton";
import { SidebarChats, SidebarModeToggle } from "./SidebarMode";
import { isGeneralistAgentEnabled, parseWorkspace, workspaceKey } from "@/features/agent-panel";
import { WorkspaceGroupHeader } from "./WorkspaceGroupHeader";
import { groupByWorkspace } from "../lib/workspace-groups";
import { useSidebarMode } from "../lib/use-sidebar-mode";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import {
  listJobsSidebar,
  listJobsSharedWithMe,
  deleteJob,
  renameOptimization,
  togglePinOptimization,
  cancelJob,
  pauseJob,
  restartJob,
  resumeJob,
} from "@/shared/lib/api";
import { runHref, sourceFromParam, type ApiSource } from "@/shared/lib/api-route";
import type { SidebarJobItem } from "@/shared/lib/api";
import {
  STATUS_DOT_COLOR,
  STATUS_DOT_FALLBACK,
  getStatusLabel,
  isActiveStatus,
} from "@/shared/constants/job-status";
import { optimizationRowStatus } from "@/shared/ui/sidebar-row-status";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { useJobsStream } from "@/shared/hooks/use-jobs-stream";
import { toast } from "react-toastify";
import { useSession } from "next-auth/react";
import {
  allLoaded,
  countFrom,
  groupJobsByRecency,
  loadRuns,
  refreshLimit,
  runKey,
  useHostedRetry,
} from "@/features/sidebar";
import { AccountMenu } from "@/shared/layout/account-menu";
import { UpdateButton } from "@/shared/layout/update-button";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useIsCurrentSide, useSourceSwap } from "@/shared/hooks/use-source-swap";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { ShareDialog } from "@/features/optimizations";
import { StorageMeter } from "@/features/storage";
import { useNewOptimization } from "@/features/submit";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { perLocale } from "@/shared/lib/per-locale";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { recentResumableId } from "@/shared/lib/recent-session";
import { TERMS } from "@/shared/lib/terms";
import { APP_PAGES } from "@/shared/lib/app-pages";
import { APP_PAGE_ICONS, appPageLabel } from "@/shared/lib/app-pages-ui";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
} from "@/shared/ui/compact-popover-menu";
import {
  SIDEBAR_ROW_ACTIVE_CLASS,
  SIDEBAR_ROW_CLASS,
  SIDEBAR_ROW_HIT_CLASS,
  SIDEBAR_ROW_IDLE_CLASS,
  SIDEBAR_ROW_MENU_CLASS,
  SIDEBAR_ROW_OPEN_CLASS,
  SIDEBAR_ROW_TRAILING_CLASS,
  SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
} from "@/shared/ui/sidebar-row";
import { Input } from "@/shared/ui/primitives/input";
import { NewOptimizationButton, SidebarFilterMenu } from "./SidebarHeadingActions";
import { SIDEBAR_COLLAPSED_STORAGE_KEY, useSidebarCollapsed } from "../hooks/use-sidebar-collapsed";
import { useChatsOnExpand } from "../hooks/use-chats-on-expand";
import {
  DEFAULT_RUN_VIEW,
  applyRunView,
  filterByOwner,
  freshPolls,
  landPages,
  mergeRunLists,
  parseRunView,
  newlyShownLists,
  pagedLists,
  pollLists,
  removeRun,
  streamActive,
  type RunView,
} from "../lib/run-view";
import { ROW_MOTION, rowTransition } from "../lib/row-motion";
import {
  RUN_GROUPS_COLLAPSED_KEY,
  readCollapsedGroups,
  toggleCollapsedGroup,
} from "../lib/collapsed-groups";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { SharedItemMenuItems, useSharedItemActions } from "@/shared/ui/shared-item-menu";

const NAV_ITEMS = perLocale(() =>
  APP_PAGES.filter((page) => page.sidebar).map((page) => ({
    href: page.href,
    label: appPageLabel(page),
    icon: APP_PAGE_ICONS[page.id],
    match: page.match ?? [page.href],
  })),
);

const PAGE_SIZE = 20;

const SIDEBAR_MIN_WIDTH = 210;
const SIDEBAR_MAX_WIDTH = 420;
const SIDEBAR_DEFAULT_WIDTH = 291;
// Icon-rail width when collapsed: just enough to center a nav icon (and the
// account avatar / storage icon) with comfortable padding.
const SIDEBAR_COLLAPSED_WIDTH = 64;
// Drag-to-collapse hysteresis. While expanded, the rail shrinks with the cursor
// and rests at its min; only pulling the grip in past COLLAPSE_AT (well under
// the min) snaps it shut. While collapsed, pushing the grip back out past
// EXPAND_AT re-expands it. The gap between the two thresholds means a jittery
// hand near the edge can't rapidly toggle the state — that gap is what a single
// threshold lacked, so it flickered between the icon rail and the min width.
const SIDEBAR_COLLAPSE_AT = 150;
const SIDEBAR_EXPAND_AT = 196;
const SIDEBAR_WIDTH_STORAGE_KEY = "app.sidebar.width";
const SIDEBAR_VIEW_STORAGE_KEY = "app.sidebar.view";
const DESKTOP_MQ = "(min-width: 768px)";

/** The two run lists the sidebar merges: runs the caller owns, and runs shared with them. */
type RunList = "mine" | "shared";
type RunLists = Record<RunList, SidebarJobItem[]>;
const RUN_LISTS: readonly RunList[] = ["mine", "shared"];
const NO_RUNS: RunLists = { mine: [], shared: [] };
const BOTH_LISTS = { mine: true, shared: true } as const;

/** Clamp a candidate sidebar width to the resizable range, rounded to a whole px. */
function clampSidebarWidth(n: number): number {
  return Math.max(SIDEBAR_MIN_WIDTH, Math.min(SIDEBAR_MAX_WIDTH, Math.round(n)));
}

export function Sidebar() {
  const pathname = usePathname();
  const newOptimization = useNewOptimization();
  const router = useRouter();
  const searchParams = useSearchParams();
  const activeSource = sourceFromParam(searchParams.get("source"));
  const { data: session } = useSession();
  const sessionUser = sessionIdentity(session);
  const isAdmin = (session?.user as { role?: string } | undefined)?.role === "admin";
  const isRtl = getActiveDir() === "rtl";

  const chatsEnabled = isGeneralistAgentEnabled();
  const [mode, setMode] = useSidebarMode(chatsEnabled);
  // One list on screen, two lists on the server. Each pages on its own; the
  // view's owner filter picks which rows show.
  const [lists, setLists] = React.useState<RunLists>(NO_RUNS);
  const [listsDone, setListsDone] = React.useState<Record<RunList, boolean>>({
    mine: false,
    shared: false,
  });
  const [loadingMore, setLoadingMore] = React.useState(false);
  const [view, setView] = React.useState<RunView>(DEFAULT_RUN_VIEW);
  const paged = React.useMemo(() => pagedLists(view.owner, listsDone), [view.owner, listsDone]);
  const loadedAll = !paged.mine && !paged.shared;
  const [width, setWidth] = React.useState(SIDEBAR_DEFAULT_WIDTH);
  // Arms the collapse/expand width glide for the discrete snap only; continuous
  // resize drags leave it false so the rail tracks the cursor 1:1.
  const [snapping, setSnapping] = React.useState(false);
  const [isDesktop, setIsDesktop] = React.useState(true);
  const armSnap = React.useCallback(() => setSnapping(true), []);
  // Collapse is a desktop-only affordance: the mobile drawer always shows the
  // full rail, so the hook gates the icon-rail on the breakpoint.
  const { collapsed, isCollapsed, setCollapsed, setCollapsedPersist } = useSidebarCollapsed(isDesktop, armSnap);
  const effectiveWidth = isCollapsed ? SIDEBAR_COLLAPSED_WIDTH : width;
  useChatsOnExpand(isCollapsed, pathname, chatsEnabled, setMode);
  // Collapsed tooltips read toward the content area: right in LTR, left in RTL.
  const tooltipSide = isRtl ? "left" : "right";

  // Width is a desktop affordance — the mobile drawer uses a viewport-capped
  // width regardless. Hydrate the persisted width client-side (SSR can't read
  // localStorage without risking a mismatch) and track the desktop breakpoint.
  React.useEffect(() => {
    try {
      const raw = window.localStorage.getItem(SIDEBAR_WIDTH_STORAGE_KEY);
      const n = raw ? Number(raw) : NaN;
      if (Number.isFinite(n)) setWidth(clampSidebarWidth(n));
      setCollapsed(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === "1");
      setView(parseRunView(window.localStorage.getItem(SIDEBAR_VIEW_STORAGE_KEY)));
    } catch {
      /* localStorage unavailable */
    }
    const mq = window.matchMedia(DESKTOP_MQ);
    const update = () => setIsDesktop(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);

  const persistWidth = React.useCallback((next: number) => {
    const clamped = clampSidebarWidth(next);
    setWidth(clamped);
    try {
      window.localStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(clamped));
    } catch {
      /* noop */
    }
  }, []);

  // Drag-resize doubles as the collapse control. The rail is pinned to the
  // inline-start edge (left in LTR, right in RTL), so the dragged inline-end
  // edge maps to clientX in LTR and to (innerWidth - clientX) in RTL.
  //
  // ``persistWidth`` clamps to [min, max], so while expanded the rail tracks the
  // cursor and simply rests at its min — pulling in further does nothing until
  // the cursor crosses COLLAPSE_AT, which snaps to the icon rail. ``dragCollapsed``
  // holds the drag's own collapsed flag so the hysteresis compares against where
  // this gesture last committed, not a stale render value; that's what keeps a
  // jittery hand from toggling on a single pixel.
  const resizingRef = React.useRef(false);
  const startResize = React.useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      resizingRef.current = true;
      let dragCollapsed = collapsed;
      const prevUserSelect = document.body.style.userSelect;
      const prevCursor = document.body.style.cursor;
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";
      const onMove = (ev: MouseEvent) => {
        if (!resizingRef.current) return;
        const raw = isRtl ? window.innerWidth - ev.clientX : ev.clientX;
        if (dragCollapsed) {
          if (raw > SIDEBAR_EXPAND_AT) {
            dragCollapsed = false;
            // Discrete snap back to text mode — glide the width jump.
            setSnapping(true);
            setCollapsedPersist(false);
            persistWidth(raw);
          }
        } else if (raw < SIDEBAR_COLLAPSE_AT) {
          dragCollapsed = true;
          // Discrete snap to the icon rail — glide the width jump.
          setSnapping(true);
          setCollapsedPersist(true);
        } else {
          // Continuous resize within range: track the cursor 1:1, no transition.
          setSnapping(false);
          persistWidth(raw);
        }
      };
      const onUp = () => {
        resizingRef.current = false;
        document.body.style.userSelect = prevUserSelect;
        document.body.style.cursor = prevCursor;
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    },
    [collapsed, isRtl, persistWidth, setCollapsedPersist],
  );

  // Sidebar infinite scroll: fetchData (polling + external invalidation)
  // re-requests each side's loaded row count (at least PAGE_SIZE) so a
  // background 30s refresh doesn't truncate the user's scrolled position
  // back to page 1. The ref lives outside React state so fetchData doesn't
  // need to be re-created when the loaded rows change.
  const loadedItemsRef = React.useRef<RunLists>(NO_RUNS);
  // For each list, the count of landed loadMore pages. A poll that started
  // before a page landed drops its result for that list (see freshPolls).
  const pageSeqRef = React.useRef({ mine: 0, shared: 0 });
  // Synchronous in-flight guard: setLoadingMore is async, so the observer
  // can fire twice before React re-renders. The ref blocks the second call.
  const loadingMoreRef = React.useRef(false);
  const listRef = React.useRef<HTMLDivElement>(null);
  const sentinelRef = React.useRef<HTMLDivElement | null>(null);

  const hostedRetry = useHostedRetry();
  const { web } = useResourceMode();
  // The side the listed runs belong to; the other side's runs never show.
  const [jobsSide, setJobsSide] = React.useState(web);
  const swapping = useSourceSwap(web) || jobsSide !== web;
  const isCurrentSide = useIsCurrentSide(web);
  const listPage = React.useCallback(
    (list: RunList, source: ApiSource, limit: number, offset: number) =>
      list === "shared"
        ? listJobsSharedWithMe({ limit, offset, source })
        : listJobsSidebar({
            username: isAdmin ? undefined : sessionUser || undefined,
            limit,
            offset,
            source,
          }),
    [isAdmin, sessionUser],
  );
  // The polls read only the lists the owner filter shows.
  const ownerRef = React.useRef(view.owner);
  const ownActiveRef = React.useRef(false);
  const fetchData = React.useCallback(async (read: { mine: boolean; shared: boolean } = BOTH_LISTS) => {
    const started = { ...pageSeqRef.current };
    try {
      // A linked Mac lists the side picked in the header. A failed or
      // skipped list keeps the rows already shown.
      const [mineRead, sharedRead] = await Promise.all([
        read.mine
          ? loadRuns(
              (source) =>
                listPage("mine", source, refreshLimit(loadedItemsRef.current.mine, source, PAGE_SIZE, 200), 0),
              web,
              !web,
            )
          : null,
        read.shared
          ? loadRuns(
              (source) =>
                listPage("shared", source, refreshLimit(loadedItemsRef.current.shared, source, PAGE_SIZE, 200), 0),
              web,
              !web,
            ).catch((err: unknown) => {
              console.warn("sidebar shared fetch failed:", err);
              return null;
            })
          : null,
      ]);
      // Drop the response if the user has since switched sides: applying it
      // would replace the newer list with stale rows.
      if (!isCurrentSide(web)) return;
      if (mineRead || sharedRead) {
        hostedRetry.failed((mineRead?.hostedFailed ?? false) || (sharedRead?.hostedFailed ?? false));
      }
      const { mine, shared } = freshPolls({ mine: mineRead, shared: sharedRead }, started, pageSeqRef.current);
      const next = {
        mine: mine?.items ?? loadedItemsRef.current.mine,
        shared: shared?.items ?? loadedItemsRef.current.shared,
      };
      loadedItemsRef.current = next;
      setLists(next);
      setJobsSide(web);
      setListsDone((prev) => ({
        mine: mine ? allLoaded(mine.items, mine.totals) : prev.mine,
        shared: shared ? allLoaded(shared.items, shared.totals) : prev.shared,
      }));
    } catch (err) {
      console.warn("sidebar fetch failed:", err);
      if (isCurrentSide(web)) setJobsSide(web);
    }
  }, [listPage, hostedRetry.failed, web, isCurrentSide]);

  React.useEffect(() => {
    const read = newlyShownLists(ownerRef.current, view.owner, ownActiveRef.current);
    ownerRef.current = view.owner;
    if (read) void fetchData(read);
  }, [view.owner, fetchData]);

  React.useEffect(() => {
    // Dep change (login / admin toggle) — reset depth so the next fetch
    // starts fresh at one page.
    loadedItemsRef.current = NO_RUNS;
    void fetchData();
    const tick = () => {
      if (document.visibilityState === "visible") void fetchData(pollLists(ownerRef.current, ownActiveRef.current));
    };
    const interval = setInterval(tick, 30000);
    // Catch up immediately when the tab becomes visible after being hidden.
    const onVisibility = () => {
      if (document.visibilityState === "visible") void fetchData();
    };
    document.addEventListener("visibilitychange", onVisibility);
    const onJobsChanged = () => fetchData();
    window.addEventListener("optimizations-changed", onJobsChanged);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("optimizations-changed", onJobsChanged);
    };
  }, [fetchData]);

  // A hosted retry or a relink refetches the loaded depth; it must not reset
  // the pages the user has scrolled to.
  React.useEffect(() => {
    if (hostedRetry.reloadKey) void fetchData();
  }, [hostedRetry.reloadKey]);

  const loadMore = React.useCallback(async () => {
    if (loadingMoreRef.current || loadedAll) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    try {
      const pending = RUN_LISTS.filter((list) => paged[list]);
      // Each list, and each side in it, pages from its own loaded count.
      const pages = await Promise.all(
        pending.map((list) =>
          loadRuns(
            (source) => listPage(list, source, PAGE_SIZE, countFrom(lists[list], source)),
            web,
            !web,
          ).catch((err: unknown) => {
            // One failed list keeps its rows; the other list's page still lands.
            console.warn(`sidebar loadMore ${list} failed:`, err);
            return null;
          }),
        ),
      );
      if (!isCurrentSide(web)) return;
      // The ref holds the newest rows, also a poll result that landed while
      // this page was in flight.
      const landed = landPages(loadedItemsRef.current, pending, pages);
      if (!landed) return;
      pending.forEach((list, i) => {
        if (pages[i]) pageSeqRef.current[list] += 1;
      });
      loadedItemsRef.current = landed.lists;
      setLists(landed.lists);
      setListsDone((was) => ({ ...was, ...landed.done }));
    } catch (err) {
      console.warn("sidebar loadMore failed:", err);
    } finally {
      loadingMoreRef.current = false;
      setLoadingMore(false);
    }
  }, [loadedAll, paged, lists, listPage, web, isCurrentSide]);

  const { jobs, sharedKeys } = React.useMemo(
    () => mergeRunLists(lists, paged),
    [lists, paged],
  );
  // The Dashboard badge counts the caller's own active runs; the live stream
  // also runs for an active shared run while the polls read the shared list.
  const activeCount = React.useMemo(
    () => lists.mine.filter((j) => isActiveStatus(j.status)).length,
    [lists.mine],
  );
  const anyActive = streamActive(
    view.owner,
    activeCount > 0,
    lists.shared.some((j) => isActiveStatus(j.status)),
  );
  React.useEffect(() => {
    ownActiveRef.current = activeCount > 0;
  }, [activeCount]);
  // Live updates while jobs are active: subscribe to the shared dashboard SSE
  // stream (3s server cadence) so the running badge and per-job status pills
  // refresh within seconds of a job finishing instead of waiting up to 30s for
  // the background poll above. The 30s poll stays the baseline for the idle
  // case — it also catches jobs created in other sessions and re-opens the
  // shared stream by flipping ``activeCount`` above.
  useJobsStream({
    active: anyActive,
    onTick: () => void fetchData(pollLists(ownerRef.current, ownActiveRef.current)),
  });

  // Infinite-scroll sentinel. The sidebar scrolls in its own container
  // (``listRef``), so the observer's root must point at that element — not
  // the default viewport — otherwise the sentinel would appear "in view"
  // based on page scroll rather than sidebar scroll and fire incorrectly.
  React.useEffect(() => {
    const node = sentinelRef.current;
    const root = listRef.current;
    if (!node || !root) return;
    if (loadedAll) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) void loadMore();
      },
      { root, rootMargin: "120px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [loadedAll, loadMore, jobs.length, swapping]);

  const [deleteConfirm, setDeleteConfirm] = React.useState<{ id: string } | null>(null);
  const [deleteLoading, setDeleteLoading] = React.useState(false);

  const handleDelete = React.useCallback((e: React.MouseEvent, optimizationId: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDeleteConfirm({ id: optimizationId });
  }, []);

  const confirmDelete = async () => {
    if (!deleteConfirm) return;
    const { id } = deleteConfirm;
    setDeleteLoading(true);
    // loadMore builds on the ref, so the ref drops the row too.
    loadedItemsRef.current = removeRun(loadedItemsRef.current, id);
    setLists((prev) => removeRun(prev, id));
    try {
      await deleteJob(id);
      toast.success(msg("sidebar.delete.success"));
      window.dispatchEvent(new Event("optimizations-changed"));
      if (pathname === `/optimizations/${id}` && activeSource === "local") router.push("/");
    } catch {
      toast.error(msg("sidebar.delete.failed"));
      void fetchData();
    } finally {
      setDeleteLoading(false);
      setDeleteConfirm(null);
    }
  };

  const updateView = React.useCallback((next: RunView) => {
    setView(next);
    try {
      window.localStorage.setItem(SIDEBAR_VIEW_STORAGE_KEY, JSON.stringify(next));
    } catch {
      /* noop */
    }
  }, []);

  const listedJobs = React.useMemo(
    () => applyRunView(filterByOwner(jobs, sharedKeys, view.owner), view),
    [jobs, sharedKeys, view],
  );
  const groupedJobs = React.useMemo(
    () =>
      view.sort === "name"
        ? listedJobs.length > 0
          ? [{ label: msg("sidebar.filter.all_runs"), jobs: listedJobs }]
          : []
        : groupJobsByRecency(listedJobs),
    [listedJobs, view.sort],
  );
  const byWorkspace = view.organize === "workspace";
  const workspaceGroups = React.useMemo(
    () =>
      byWorkspace
        ? groupByWorkspace(
            listedJobs,
            (job) => {
              const workspace = parseWorkspace(job);
              return workspace ? workspaceKey(workspace) : null;
            },
            (job) => new Date(job.created_at ?? 0).getTime() || 0,
          )
        : [],
    [byWorkspace, listedJobs],
  );
  // The stored closed groups load after the first paint, as the view does.
  const [collapsedGroups, setCollapsedGroups] = React.useState<ReadonlySet<string>>(
    () => new Set(),
  );
  React.useEffect(() => {
    setCollapsedGroups(readCollapsedGroups(RUN_GROUPS_COLLAPSED_KEY));
  }, []);
  const toggleGroup = React.useCallback((key: string) => {
    setCollapsedGroups((current) => toggleCollapsedGroup(RUN_GROUPS_COLLAPSED_KEY, current, key));
  }, []);

  const isOpenRun = (job: SidebarJobItem) =>
    pathname === `/optimizations/${job.optimization_id}` &&
    activeSource === (job.source ?? "local");
  const renderJob = (job: SidebarJobItem, isShared: boolean) => (
    <JobRow
      key={runKey(job)}
      job={job}
      isShared={isShared}
      isActive={isOpenRun(job)}
      onDelete={handleDelete}
      onRefresh={fetchData}
    />
  );

  // The first page lands into an empty list; remembering its groups lets that
  // first load draw the same date headings and rows instead of three bare bones.
  const runGroupsHint = useLayoutHint<number[]>(SIDEBAR_RUNS_LAYOUT_KEY);
  const runGroupSizes = groupedJobs.map((group) => group.jobs.length).join(",");
  React.useEffect(() => {
    if (!runGroupSizes) return;
    rememberLayout(SIDEBAR_RUNS_LAYOUT_KEY, sidebarRunGroups(runGroupSizes.split(",").map(Number)));
  }, [runGroupSizes]);

  const deleteJobInfo = React.useMemo(() => {
    if (!deleteConfirm) return null;
    const job = jobs.find((j) => runKey(j) === `local:${deleteConfirm.id}`);
    if (!job) return { name: deleteConfirm.id, id: deleteConfirm.id };
    const name =
      job.name ||
      [job.module_name, job.optimizer_name].filter(Boolean).join(" · ") ||
      job.optimization_id.slice(0, 8);
    return { name, id: job.optimization_id };
  }, [deleteConfirm, jobs]);

  // The sidebar is position:fixed on desktop (a locked rail), so it's out of the
  // shell's flow and can't reserve its own width. Publish the live width as a CSS
  // var the shell's <main> consumes for its inline margin — one source of truth,
  // updated as the rail is dragged so content and rail never overlap.
  //
  // ``data-sidebar-snapping`` arms the matched rail-width / main-margin glide
  // (globals.css) for the discrete collapse/expand snap only. useLayoutEffect,
  // not useEffect: the attribute must be on <html> *before* the browser paints
  // the new width, or the snap paints once — unanimated — before the transition
  // could arm, which is exactly the jump this smooths out. Cleared on the next
  // continuous drag and when the glide's transitionend fires.
  React.useLayoutEffect(() => {
    const root = document.documentElement;
    root.style.setProperty("--app-sidebar-width", `${effectiveWidth}px`);
    if (snapping) root.setAttribute("data-sidebar-snapping", "");
    else root.removeAttribute("data-sidebar-snapping");
    if (isCollapsed) root.setAttribute("data-sidebar-collapsed", "");
    else root.removeAttribute("data-sidebar-collapsed");
  }, [effectiveWidth, snapping, isCollapsed]);

  return (
    <aside
      className={cn(
        "app-sidebar-rail relative flex h-full shrink-0 flex-col overflow-hidden border-e transition-colors duration-200",
        isCollapsed ? "border-sidebar-border/40 bg-background" : "border-sidebar-border/60 bg-sidebar",
      )}
      style={{ width: isDesktop ? `${effectiveWidth}px` : `min(${width}px, 88vw)` }}
      onTransitionEnd={(e) => {
        // Disarm once the collapse/expand width glide lands so the next
        // continuous drag tracks the cursor 1:1. Guard against transitionend
        // bubbling up from descendant width animations (e.g. the storage bar).
        if (e.target === e.currentTarget && e.propertyName === "width") setSnapping(false);
      }}
    >
      {/* Drag-to-resize grip on the rail's inline-end edge (desktop only — the
          mobile drawer isn't resizable). Also the collapse control: dragging it
          past the threshold snaps the rail shut, and it stays grabbable on the
          collapsed rail's edge to drag back open. Invisible until hovered, then a
          primary hairline; the grab math is mirrored for RTL in ``startResize``.
          Dragging needs a mouse or trackpad, and a 44px finger strip would lie
          over every row's menu button on iPad, so the grip is removed when the
          device has no fine pointer and pinned to its 6px hairline otherwise. */}
      <button
        type="button"
        onMouseDown={startResize}
        aria-label={msg("auto.features.sidebar.components.sidebar.literal.15")}
        tabIndex={-1}
        className="group absolute inset-y-0 end-0 z-20 hidden w-1.5 cursor-col-resize md:block any-pointer-coarse:min-w-0! not-any-pointer-fine:hidden"
      >
        <span
          aria-hidden="true"
          className="absolute inset-y-0 end-0 w-px bg-transparent transition-colors duration-150 group-hover:bg-primary-fill/30 group-active:bg-primary-fill/50"
        />
      </button>
      <div className="flex flex-col h-full">
        <nav
          className={cn("flex flex-col gap-1 pb-3 pt-3", isCollapsed ? "px-2" : "px-3")}
          role="navigation"
          aria-label={msg("auto.features.sidebar.components.sidebar.literal.7")}
        >
          {/* Expanded, New optimization is the Optimizations heading's button; the
              icon rail hides that heading, so it keeps this entry. */}
          {NAV_ITEMS.filter((item) => isCollapsed || item.href !== "/submit").map((item) => (
            <NavItem
              key={item.href}
              href={item.href}
              label={item.label}
              Icon={item.icon}
              collapsed={isCollapsed}
              tooltipSide={tooltipSide}
              active={
                item.href === "/"
                  ? pathname === "/"
                  : item.match.some((prefix) => pathname.startsWith(prefix))
              }
              badge={
                item.href === "/" && activeCount > 0 ? activeCount : null
              }
              setupAnchor={item.href === "/submit" ? "new-optimization" : undefined}
              resume={
                item.href === "/submit"
                  ? { kind: "optimization", detailBase: "/optimizations" }
                  : undefined
              }
              onStart={
                item.href === "/submit" && pathname !== "/submit"
                  ? newOptimization.start
                  : undefined
              }
            />
          ))}
        </nav>
        {newOptimization.dialog}

        <div
          aria-hidden="true"
          className={cn("mx-3 h-px bg-sidebar-border/40", isCollapsed && "hidden")}
        />

        {chatsEnabled && (
          <SidebarModeToggle
            mode={mode}
            onChange={setMode}
            className={cn("mx-3 mt-2.5", isCollapsed && "hidden")}
          />
        )}

        {/* The Chats view. The run list below stays mounted while hidden, as
            the Dashboard nav badge reads from its fetch. */}
        {chatsEnabled && (
          <div
            className={cn(
              "min-h-0 flex-1 overflow-y-auto px-3 pb-2 no-scrollbar",
              (isCollapsed || mode !== "chats") && "hidden",
            )}
          >
            <SidebarChats active={mode === "chats" && !isCollapsed} />
          </div>
        )}

        <div
          className={cn(
            "mx-3 mt-2 flex items-center gap-0.5 ps-2 pe-0.5",
            (isCollapsed || mode !== "optimizations") && "hidden",
          )}
        >
          <p className="flex-1 truncate text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
            {msg("sidebar.runs_heading")}
          </p>
          <SidebarFilterMenu view={view} onChange={updateView} />
          <NewOptimizationButton
            onStart={pathname !== "/submit" ? newOptimization.start : undefined}
          />
        </div>

        {/* Collapsed rail hides the run list (no icon form for a text list), but
            the data layer keeps polling — the Dashboard nav badge count reads
            from the same fetch — so hide rather than unmount. */}
        <div
          className={cn(
            "flex-1 overflow-hidden flex flex-col min-h-0",
            (isCollapsed || mode !== "optimizations") && "hidden",
          )}
          data-setup="runs"
        >
          <div ref={listRef} className="flex-1 overflow-y-auto px-3 pt-1 pb-2 no-scrollbar">
            {!swapping && (
              <div className="swap-in">
                <AnimatePresence mode="wait" initial={false}>
                  <motion.div
                    key="runs"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.14, ease: "easeOut" }}
                  >
                    {byWorkspace &&
                      workspaceGroups.map((group) => {
                        const key = group.key ?? "none";
                        const open = !collapsedGroups.has(key);
                        return (
                          <div key={key} className="mt-2 first:mt-0">
                            <WorkspaceGroupHeader
                              workspace={group.items[0] ? parseWorkspace(group.items[0]) : null}
                              open={open}
                              onToggle={() => toggleGroup(key)}
                            />
                            {open &&
                              group.items.map((job) => renderJob(job, sharedKeys.has(runKey(job))))}
                          </div>
                        );
                      })}
                    {/* One flat list, not a div per group, so a run keeps its
                        element when a sort moves it under another heading. */}
                    {!byWorkspace && (
                      <AnimatePresence initial={false}>
                        {groupedJobs.flatMap((group, groupIdx) => [
                          <motion.p
                            key={`group:${group.label}`}
                            layout="position"
                            initial={ROW_MOTION.initial}
                            animate={ROW_MOTION.animate}
                            exit={ROW_MOTION.exit}
                            transition={rowTransition(0)}
                            className={cn(
                              "flex items-center gap-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60 px-2 py-1.5",
                              groupIdx > 0 && "mt-2",
                            )}
                          >
                            <span>{group.label}</span>
                            <span className="tabular-nums text-muted-foreground/40 font-normal">
                              {group.jobs.length}
                            </span>
                          </motion.p>,
                          ...group.jobs.map((job, idx) => (
                            <motion.div
                              key={runKey(job)}
                              layout="position"
                              initial={ROW_MOTION.initial}
                              animate={ROW_MOTION.animate}
                              exit={ROW_MOTION.exit}
                              transition={rowTransition(idx)}
                            >
                              {renderJob(job, sharedKeys.has(runKey(job)))}
                            </motion.div>
                          )),
                        ])}
                      </AnimatePresence>
                    )}
                    {groupedJobs.length > 0 && <div className="h-2" aria-hidden="true" />}
                    {loadedAll && groupedJobs.length === 0 && jobs.length > 0 && (
                      <p className="px-2 py-6 text-center text-[0.6875rem] text-muted-foreground/60">
                        {msg("sidebar.filter.no_match")}
                      </p>
                    )}
                    {loadedAll &&
                      !hostedRetry.pending &&
                      groupedJobs.length === 0 &&
                      jobs.length === 0 && (
                      <EmptyState
                        icon={PaperPlaneTilt}
                        iconWrap="tile"
                        title={msg(
                          view.owner === "shared" ? "sidebar.shared.empty" : "sidebar.mine.empty",
                        )}
                        className="px-1 py-10 [&_p]:text-balance"
                      />
                    )}
                  </motion.div>
                </AnimatePresence>
              </div>
            )}
            {(swapping || ((loadingMore || hostedRetry.pending) && jobs.length === 0)) && (
              <SidebarRunsSkeleton groups={runGroupsHint} />
            )}
            {loadingMore && jobs.length > 0 && (
              <div className="px-1 pt-1 pb-2" aria-hidden="true">
                <SidebarMoreSkeleton />
              </div>
            )}
            {/* No paging during a Local/Web swap: the rows on hand belong to the other side. */}
            {!loadedAll && !swapping && (
              <div ref={sentinelRef} aria-hidden="true" className="h-1 w-full" />
            )}
          </div>
        </div>

        {/* Collapsed rail has no scrolling list to fill the middle, so a plain
            spacer keeps the footer pinned to the bottom. */}
        {isCollapsed && <div className="flex-1" aria-hidden="true" />}

        <div className="border-t border-sidebar-border/60">
          {/* The Mac's own data has no storage budget (SKY-1187). */}
          {(!isLocalMode() || web) && <StorageMeter collapsed={isCollapsed} />}
          <div
            className={cn(
              "py-2",
              isCollapsed ? "flex flex-col items-center gap-2 px-2" : "flex items-center gap-1 px-2",
            )}
            data-setup="account"
          >
            <div className={isCollapsed ? "contents" : "min-w-0 flex-1"}>
              <AccountMenu collapsed={isCollapsed} />
            </div>
            {/* The Mac app's update control sits at the end of the account row, as in Codex. */}
            <UpdateButton tooltipSide={isCollapsed ? tooltipSide : "top"} />
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={deleteConfirm !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteConfirm(null);
        }}
        variant="danger"
        title={`${msg("auto.features.sidebar.components.sidebar.3")}${TERMS.optimization}`}
        description={
          <>
            {`${msg("auto.features.sidebar.components.sidebar.4")}${TERMS.optimization}`}{" "}
            <span className="font-semibold text-foreground break-words" dir="auto">
              {deleteJobInfo?.name}
            </span>
            ? {msg("delete.irreversible")}
          </>
        }
        cancelLabel={msg("auto.features.sidebar.components.sidebar.5")}
        confirmLabel={msg("auto.features.sidebar.components.sidebar.literal.10")}
        onConfirm={confirmDelete}
        pending={deleteLoading}
      />
    </aside>
  );
}

/**
 * One primary-nav entry: an icon + label row (with an optional count badge), gold
 * "you are here" treatment when active, and a subtle inline-start nudge on hover.
 */
function NavItem({
  href,
  label,
  Icon,
  active,
  badge,
  collapsed,
  tooltipSide,
  setupAnchor,
  resume,
  onStart,
}: {
  href: string;
  label: string;
  Icon: React.ComponentType<{ className?: string }>;
  active: boolean;
  badge: number | null;
  /** Icon-only rail: hide the label and name the entry via a hover tooltip. */
  collapsed: boolean;
  /** Which side the collapsed tooltip opens toward (content-ward). */
  tooltipSide: "left" | "right";
  /** ``data-setup`` anchor for the entry a first-login setup stop points at. */
  setupAnchor?: string;
  resume?: { kind: "optimization"; detailBase: string };
  /** Opens the entry in place of its link, as a new optimization offers a left setup. */
  onStart?: () => void;
}) {
  const router = useRouter();
  // When this entry can resume a recent session, decide at click time: if the
  // user left one within the resume window, reopen it; otherwise fall through to
  // the plain href (start a new session). Checked on click so the time window is
  // measured live, not at render.
  const onClick = resume
    ? (e: React.MouseEvent) => {
        // Let modifier-clicks (open-in-new-tab) fall through to the plain href.
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        const id = recentResumableId(resume.kind);
        if (!id && !onStart) return;
        e.preventDefault();
        if (id) router.push(`${resume.detailBase}/${id}`);
        else onStart?.();
      }
    : undefined;

  if (collapsed) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <Link
            href={href}
            onClick={onClick}
            data-setup={setupAnchor}
            aria-label={label}
            aria-current={active ? "page" : undefined}
            className={cn(
              "group relative flex items-center justify-center rounded-lg p-2.5 transition-colors duration-200",
              active
                ? "bg-primary-fill text-primary-foreground"
                : "text-sidebar-foreground/60 hover:bg-sidebar-accent/40 hover:text-sidebar-foreground",
            )}
          >
            <Icon
              className={cn(
                "size-5 shrink-0 transition-colors duration-200",
                active ? "text-primary-foreground" : "group-hover:text-sidebar-foreground",
              )}
            />
            {badge != null && (
              <CountBadge
                overlay
                className={cn(active && "bg-primary-foreground text-primary-fill")}
              >
                {badge}
              </CountBadge>
            )}
          </Link>
        </TooltipTrigger>
        <TooltipContent side={tooltipSide}>{label}</TooltipContent>
      </Tooltip>
    );
  }

  return (
    <Link
      href={href}
      onClick={onClick}
      data-setup={setupAnchor}
      className={cn(
        "group relative flex min-h-[44px] items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-all duration-200 lg:min-h-0",
        active
          ? "text-primary-foreground"
          : "text-sidebar-foreground/60 hover:translate-x-[-2px] hover:bg-sidebar-accent/40 hover:text-sidebar-foreground",
      )}
    >
      {active && (
        <motion.div
          layoutId="sidebar-active"
          className="absolute inset-0 rounded-lg bg-primary-fill"
          transition={{ type: "spring", stiffness: 350, damping: 28 }}
        />
      )}
      <span className="relative z-10 flex items-center gap-2.5 flex-1 min-w-0">
        <Icon
          className={cn(
            "size-4 shrink-0 transition-colors duration-200",
            active ? "text-primary-foreground" : "group-hover:text-sidebar-foreground",
          )}
        />
        <span className="truncate flex-1">{label}</span>
        {badge != null && (
          <CountPill
            active
            className={cn("shrink-0", active && "bg-primary-foreground text-primary-fill")}
          >
            {badge}
          </CountPill>
        )}
      </span>
    </Link>
  );
}

/** Whether a sidebar row offers Cancel: the cancel route also cancels a paused run (SKY-800). */
export function canCancelRun(canEdit: boolean, status: string): boolean {
  return canEdit && (isActiveStatus(status) || status === "paused");
}

/** Whether a sidebar row offers Pause: only an active run can pause, even if `pausable` is still set. */
export function canPauseRun(
  canEdit: boolean,
  status: string,
  pausable: boolean | undefined,
): boolean {
  return canEdit && isActiveStatus(status) && !!pausable;
}

function JobRow({
  job,
  isShared,
  isActive,
  onDelete,
  onRefresh,
}: {
  job: SidebarJobItem;
  isShared: boolean;
  isActive: boolean;
  onDelete: (e: React.MouseEvent, id: string) => void;
  onRefresh: () => void;
}) {
  const router = useRouter();
  const isRtl = getActiveDir() === "rtl";
  const [menuOpen, setMenuOpen] = React.useState(false);
  const [renaming, setRenaming] = React.useState(false);
  const [renameValue, setRenameValue] = React.useState("");
  const renameRef = React.useRef<HTMLInputElement>(null);
  // Row actions call local routes, so hosted runs offer none.
  const hasMenu = job.source !== "hosted";
  const displayName =
    job.name ||
    [job.module_name, job.optimizer_name].filter(Boolean).join(" · ") ||
    job.optimization_id.slice(0, 8);

  // Shared rows carry the caller's grant role; gate row actions by what that
  // role permits server-side. Rename/rerun/pin are editor+; share/delete are
  // owner-only (and a shared-with-me row is never one the caller owns). On the
  // "mine" tab the caller is always owner/admin, so everything is allowed.
  const canEdit = !isShared || job.role === "editor" || job.role === "owner";
  const shared = useSharedItemActions(
    { kind: "optimizations", id: job.optimization_id, name: displayName, role: job.role },
    {
      onChanged: () => window.dispatchEvent(new Event("optimizations-changed")),
      onRemoved: () => {
        if (isActive) router.push("/");
      },
    },
  );

  React.useEffect(() => {
    if (renaming) renameRef.current?.focus();
  }, [renaming]);

  const [shareOpen, setShareOpen] = React.useState(false);

  // Open the same Drive-style sharing dialog the optimization page uses, instead
  // of a bare link copy — the dialog itself offers copy plus roles and visibility.
  const handleShare = () => {
    setMenuOpen(false);
    setShareOpen(true);
  };

  const handleClone = () => {
    setMenuOpen(false);
    router.push(`/submit?clone=${job.optimization_id}`);
  };

  const handleRetry = async () => {
    setMenuOpen(false);
    try {
      await restartJob(job.optimization_id);
      toast.success(msg("sidebar.rerun.success"));
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
      // Restart re-runs the same id in place — open that run, not a new one.
      router.push(`/optimizations/${job.optimization_id}`);
    } catch (err) {
      // Surface the real backend reason (quota 429, wrong-status 409, …) like
      // the detail-view retry does, falling back to the generic message.
      toast.error(userErrorMessage(err, msg("sidebar.rerun.failed")));
    }
  };

  const handleResume = async () => {
    setMenuOpen(false);
    try {
      await resumeJob(job.optimization_id);
      toast.success(msg("sidebar.resume.success"));
      // Resume continues the same run in place — refresh the list rather than
      // navigating to a new id.
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("sidebar.resume.failed")));
    }
  };

  const handlePause = async () => {
    setMenuOpen(false);
    try {
      await pauseJob(job.optimization_id);
      toast.success(msg("optimization.pause.success"));
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("optimization.pause.failed")));
    }
  };

  const handleCancel = async () => {
    setMenuOpen(false);
    try {
      await cancelJob(job.optimization_id);
      toast.success(msg("optimization.cancel.sent"));
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("optimization.cancel.failed")));
    }
  };

  // Enter triggers handleRename, then setRenaming(false) blurs the input,
  // which fires onBlur → handleRename again. Guard against the double-fire.
  const renameSubmittedRef = React.useRef(false);
  const handleRename = async () => {
    if (renameSubmittedRef.current) return;
    renameSubmittedRef.current = true;
    const newName = renameValue.trim();
    if (!newName || newName === (job.name ?? "")) {
      setRenaming(false);
      renameSubmittedRef.current = false;
      return;
    }
    try {
      await renameOptimization(job.optimization_id, newName);
      toast.success(msg("sidebar.rename.success"));
      window.dispatchEvent(
        new CustomEvent("optimization-renamed", {
          detail: { optimizationId: job.optimization_id, name: newName },
        }),
      );
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
    } catch {
      toast.error(msg("sidebar.rename.failed"));
    }
    setRenaming(false);
    renameSubmittedRef.current = false;
  };

  const handlePin = async () => {
    try {
      const res = await togglePinOptimization(job.optimization_id);
      toast.success(res.pinned ? msg("sidebar.pin.on") : msg("sidebar.pin.off"));
      window.dispatchEvent(
        new CustomEvent("optimization-updated", {
          detail: { optimizationId: job.optimization_id },
        }),
      );
      window.dispatchEvent(new Event("optimizations-changed"));
      onRefresh();
    } catch {
      toast.error(msg("sidebar.generic_error"));
    }
    setMenuOpen(false);
  };

  if (renaming) {
    return (
      <div className="px-2 py-1.5">
        <Input
          ref={renameRef}
          type="text"
          value={renameValue}
          onChange={(e) => setRenameValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void handleRename();
            }
            if (e.key === "Escape") {
              renameSubmittedRef.current = true;
              setRenaming(false);
              renameSubmittedRef.current = false;
            }
          }}
          onBlur={handleRename}
          maxLength={120}
          className="h-7 px-2 text-[0.6875rem] font-medium"
          dir="auto"
        />
      </div>
    );
  }

  return (
    <div className="relative">
      <div
        className={cn(
          SIDEBAR_ROW_CLASS,
          isActive
            ? SIDEBAR_ROW_ACTIVE_CLASS
            : cn(
                "text-muted-foreground",
                menuOpen ? SIDEBAR_ROW_OPEN_CLASS : SIDEBAR_ROW_IDLE_CLASS,
              ),
        )}
      >
        <Link href={runHref(job.optimization_id, job.source)} className={SIDEBAR_ROW_HIT_CLASS}>
          {hasMenu && (
            // Touch keeps the menu button at the row's end, so the status mark leads the name there.
            <span className="hidden shrink-0 any-pointer-coarse:inline-flex">
              <StatusDot status={job.status} />
            </span>
          )}
          <span
            className="truncate font-medium leading-tight min-w-0 block text-start flex-1"
            title={displayName}
          >
            {displayName}
          </span>
          {job.automated && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="inline-flex shrink-0 items-center text-primary">
                  <Repeat
                    className="size-3.5"
                    weight="bold"
                    aria-label={msg("sidebar.automated")}
                  />
                </span>
              </TooltipTrigger>
              <TooltipContent side="right">{msg("sidebar.automated")}</TooltipContent>
            </Tooltip>
          )}
          {job.pinned && (
            <PushPin className={cn("size-2.5 shrink-0", "text-muted-foreground/60")} />
          )}
          {hasMenu ? (
            <span
              className={cn(
                SIDEBAR_ROW_TRAILING_CLASS,
                menuOpen && SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
              )}
            >
              <StatusDot status={job.status} />
            </span>
          ) : (
            <StatusDot status={job.status} />
          )}
        </Link>
        {hasMenu && (
          <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
            <PopoverPrimitive.Trigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                onClick={(e) => {
                  e.stopPropagation();
                }}
                className={SIDEBAR_ROW_MENU_CLASS}
                autoTooltip={false}
                aria-label={formatMsg("auto.features.sidebar.components.sidebar.template.3", {
                  p1: displayName,
                })}
              >
                <DotsThree
                  className={cn(
                    "size-3.5 transition-colors duration-150 motion-reduce:transition-none",
                    menuOpen && "text-foreground",
                  )}
                  aria-hidden="true"
                />
              </Button>
            </PopoverPrimitive.Trigger>
            <PopoverPrimitive.Portal>
              <PopoverPrimitive.Content
                align="end"
                side="bottom"
                sideOffset={6}
                collisionPadding={8}
                className={COMPACT_POPOVER_PANEL_CLASS}
                onClick={(e) => e.stopPropagation()}
              >
                {!isShared && (
                  <PopoverPrimitive.Close asChild>
                    <button
                      type="button"
                      onClick={handleShare}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <ShareNetwork className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                      <span className="flex-1 text-start">
                        {msg("auto.features.sidebar.components.sidebar.7")}
                      </span>
                    </button>
                  </PopoverPrimitive.Close>
                )}

                {canEdit && (
                  <PopoverPrimitive.Close asChild>
                    <button
                      type="button"
                      onClick={() => {
                        setMenuOpen(false);
                        setRenameValue(job.name ?? displayName);
                        setRenaming(true);
                      }}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <PencilSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                      <span className="flex-1 text-start">
                        {msg("auto.features.sidebar.components.sidebar.8")}
                      </span>
                    </button>
                  </PopoverPrimitive.Close>
                )}

                <PopoverPrimitive.Close asChild>
                  <button
                    type="button"
                    onClick={handleClone}
                    className={COMPACT_POPOVER_ITEM_CLASS}
                  >
                    <Copy className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                    <span className="flex-1 text-start">
                      {msg("auto.features.sidebar.components.sidebar.9")}
                    </span>
                  </button>
                </PopoverPrimitive.Close>

                {canEdit &&
                  (job.status === "failed" ||
                    job.status === "cancelled" ||
                    job.status === "paused") &&
                  (job.resumable ? (
                    <PopoverPrimitive.Close asChild>
                      <button
                        type="button"
                        onClick={handleResume}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <Play
                          className={cn(COMPACT_POPOVER_ICON_CLASS, isRtl && "-scale-x-100")}
                          aria-hidden="true"
                        />
                        <span className="flex-1 text-start">{msg("sidebar.resume")}</span>
                      </button>
                    </PopoverPrimitive.Close>
                  ) : (
                    <PopoverPrimitive.Close asChild>
                      <button
                        type="button"
                        onClick={handleRetry}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <ArrowCounterClockwise
                          className={COMPACT_POPOVER_ICON_CLASS}
                          aria-hidden="true"
                        />
                        <span className="flex-1 text-start">{msg("sidebar.rerun")}</span>
                      </button>
                    </PopoverPrimitive.Close>
                  ))}

                {canPauseRun(canEdit, job.status, job.pausable) && (
                  <PopoverPrimitive.Close asChild>
                    <button
                      type="button"
                      onClick={handlePause}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <Pause className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                      <span className="flex-1 text-start">{msg("optimization.pause")}</span>
                    </button>
                  </PopoverPrimitive.Close>
                )}
                {canCancelRun(canEdit, job.status) && (
                  <PopoverPrimitive.Close asChild>
                    <button
                      type="button"
                      onClick={handleCancel}
                      className={cn(
                        COMPACT_POPOVER_ITEM_CLASS,
                        "text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10",
                      )}
                    >
                      <XCircle
                        className={cn(COMPACT_POPOVER_ICON_CLASS, "text-destructive")}
                        aria-hidden="true"
                      />
                      <span className="flex-1 text-start">
                        {msg("auto.app.optimizations.id.page.literal.5")}
                      </span>
                    </button>
                  </PopoverPrimitive.Close>
                )}

                {canEdit && (
                  <>
                    <div role="separator" className="mx-3.5 my-1 border-t border-border/40" />
                    <PopoverPrimitive.Close asChild>
                      <button
                        type="button"
                        onClick={handlePin}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <PushPin
                          className={cn(
                            COMPACT_POPOVER_ICON_CLASS,
                            job.pinned && "text-foreground",
                          )}
                          aria-hidden="true"
                        />
                        <span className="flex-1 text-start">
                          {job.pinned
                            ? msg("auto.features.sidebar.components.sidebar.literal.13")
                            : msg("auto.features.sidebar.components.sidebar.literal.14")}
                        </span>
                      </button>
                    </PopoverPrimitive.Close>
                  </>
                )}

                {!isShared && (
                  <PopoverPrimitive.Close asChild>
                    <button
                      type="button"
                      onClick={(e) => {
                        setMenuOpen(false);
                        onDelete(e, job.optimization_id);
                      }}
                      className={cn(
                        COMPACT_POPOVER_ITEM_CLASS,
                        "text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10",
                      )}
                    >
                      <Trash
                        className={cn(COMPACT_POPOVER_ICON_CLASS, "text-destructive")}
                        aria-hidden="true"
                      />
                      <span className="flex-1 text-start">
                        {msg("auto.features.sidebar.components.sidebar.10")}
                      </span>
                    </button>
                  </PopoverPrimitive.Close>
                )}

                {isShared && (
                  <>
                    <div role="separator" className="mx-3.5 my-1 border-t border-border/40" />
                    <SharedItemMenuItems actions={shared} />
                  </>
                )}
              </PopoverPrimitive.Content>
            </PopoverPrimitive.Portal>
          </PopoverPrimitive.Root>
        )}
      </div>

      {isShared && shared.dialog}

      {!isShared && (
        <ShareDialog
          optimizationId={job.optimization_id}
          open={shareOpen}
          onOpenChange={setShareOpen}
          hideTrigger
        />
      )}
    </div>
  );
}

function StatusDot({ status }: { status: string }) {
  const rowStatus = optimizationRowStatus(isActiveStatus(status));
  // The pending fill is too faint for a thin spinning arc, so the arc takes the strong shade.
  const color =
    rowStatus === "working" && status === "pending"
      ? "var(--status-pending-strong)"
      : (STATUS_DOT_COLOR[status] ?? STATUS_DOT_FALLBACK);
  return <SidebarRowStatusMark status={rowStatus} label={getStatusLabel(status)} color={color} />;
}
