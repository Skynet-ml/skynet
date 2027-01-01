"use client";

import { notifyCopied } from "@/shared/lib/notify";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  Fragment,
} from "react";
import { motion } from "motion/react";
import Link from "next/link";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";
import { DrawnCheck, IconSwap } from "@/shared/ui/icon-swap";
import {
  CopySimple,
  XCircle,
  Square,
  Clock,
  Hash,
  TextAlignLeft,
  Code,
  TrendUp,
  Gear,
  ArrowClockwise,
  Play,
  Pause,
  HardDrive,
  Package,
  Coins,
  Repeat,
  CubeTransparent,
  Scroll,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { toast } from "react-toastify";

import { Button } from "@/shared/ui/primitives/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/shared/ui/primitives/tabs";
import { PingDot } from "@/shared/ui/ping-dot";
import { FadeIn, HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { CopyButton, useCopyToClipboard } from "@/shared/ui/copy-button";
import {
  getJob,
  cancelJob,
  pauseJob,
  resumeJob,
  getOptimizationPayload,
  STORAGE_CHANGED_EVENT,
  getContinuousState,
  unhideSharedItem,
  apiUrl,
} from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { useWait } from "@/shared/hooks/use-wait";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { OptimizationDetailSkeleton, TabBodyBone } from "./OptimizationDetailSkeleton";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { formatBytes, formatElapsed } from "@/shared/lib/formatters";
import { TERMS } from "@/shared/lib/terms";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import { ACTIVE_STATUSES, TERMINAL_STATUSES } from "@/shared/constants/job-status";
import { useRunLogStream } from "../hooks/use-run-log-stream";
import { QUOTA_FULL_EVENT, maxLogId, mergeLiveLogs, pruneLiveLogs } from "../lib/run-log-merge";
import { wslSystem } from "@/features/computer-links/wsl-folders";
import { detailTabGate, useExperienceLevel } from "@/features/experience";
import type {
  OptimizationLogEntry,
  OptimizationStatusResponse,
  OptimizationPayloadResponse,
} from "@/shared/types/api";
import type { SharedOptimizationData } from "@/shared/lib/api";
import { NO_EDITS_IN_ROWS, runEdits, type EditsInRows } from "@/shared/lib/list-edits";
import { extractBlackboxScorePoints } from "../lib/blackbox";
import { runScoreDecimals } from "@/shared/lib/blackbox-scores";
import {
  canReplay,
  extractCandidates,
  minimizesRun,
  scopeToLatestLane,
} from "@/features/trajectory";
import {
  rememberRunKind,
  measureOverview,
  rememberRunShape,
  runShapeHint,
  useRunShapeHint,
  type RunShape,
} from "../lib/run-kind-hint";
import { tabRevealDelta } from "../lib/tab-reveal";
import { runCostCents } from "../lib/run-billing";
import { openDetailTab, requestedDetailTab, shownDetailTab } from "../lib/detail-tabs";
import { LogsTab } from "./LogsTab";
import { DeleteJobDialog } from "./DeleteJobDialog";
import { ShareDialog } from "./ShareDialog";
import { RunAccessBanner } from "./RunAccessBanner";
import { StatusBadge } from "@/shared/ui/status-badge";
import { ConfigTab } from "./ConfigTab";
import { CodeTab } from "./CodeTab";
import { OverviewTab } from "./OverviewTab";
import { RunLifecycleNotice } from "./RunLifecycleNotice";
import { isBudgetPause, trafficStop } from "../lib/run-lifecycle";
import { RunCostChip } from "./RunCostChip";
import { BestVersionTab, hasLocalDrafts } from "./BestVersionTab";
import { UsageTab } from "./UsageTab";
import { ContinuousTab } from "./ContinuousTab";
import { linkifyMessage } from "@/shared/lib/linkify";
import { useStreamWithPollFallback } from "@/shared/hooks/use-stream-with-poll-fallback";
import { useTabActive } from "@/shared/hooks/use-tab-active";
import { useIsPhone } from "@/shared/hooks/use-device-class";

const BLACKBOX_LOG_FETCH_DELAY_MS = 3000;
const LIVE_LOG_FETCH_DELAY_MS = 15_000;
// One underline for the whole tab row: motion moves it from the old tab to
// the new one, so it slides the full distance instead of popping. The theme
// provider's MotionConfig already honours reduced motion.
function DetailTabUnderline() {
  return (
    <motion.span
      layoutId="detail-tab-underline"
      transition={HIGHLIGHT_TRANSITION}
      className="pointer-events-none absolute inset-x-0 -bottom-0.5 h-0.5 bg-primary"
      aria-hidden="true"
    />
  );
}

/**
 * The tab row, which scrolls sideways when its tabs do not fit. It keeps the
 * active tab in view when the page opens, when the tab changes and when the
 * set of tabs changes. Only the row moves, never the page.
 */
function DetailTabsList({
  activeTab,
  tabIds,
  children,
}: {
  activeTab: string;
  tabIds: readonly string[];
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const tabKey = tabIds.join();
  useLayoutEffect(() => {
    const row = ref.current;
    const active = row?.querySelector('[role="tab"][data-state="active"]');
    if (row && active) {
      row.scrollLeft += tabRevealDelta(row.getBoundingClientRect(), active.getBoundingClientRect());
    }
  }, [activeTab, tabKey]);
  return (
    <TabsList
      ref={ref}
      variant="line"
      className="w-full justify-start gap-0 overflow-x-auto border-b border-border pb-0 no-scrollbar edge-fade-x"
    >
      {children}
    </TabsList>
  );
}

/**
 * Builds the URL that opens a detail tab and keeps the other query keys.
 *
 * Args:
 *   pathname: The run page path.
 *   search: The current query string, without the leading "?".
 *   tab: The tab to open. Overview is the default, so it drops `tab`.
 *
 * Returns:
 *   The path with the new query string.
 */
export function detailTabHref(pathname: string, search: string, tab: string): string {
  const query = new URLSearchParams(search);
  if (tab === "overview") query.delete("tab");
  else query.set("tab", tab);
  const qs = query.toString();
  return qs ? `${pathname}?${qs}` : pathname;
}

/**
 * Tells whether the tab row shows a level-gated tab.
 *
 * Args:
 *   tab: The tab to check.
 *   isShare: A share view shows every tab.
 *   levelAllows: The experience level allows the tab.
 *   linkedTab: The tab the page first opened on. A deep link to a gated tab
 *     keeps it in the row after the user clicks another tab.
 *   currentTab: The tab the URL names now. Back and Forward change it without
 *     a remount, so a gated tab they open must still show with its content.
 *
 * Returns:
 *   True when the tab row shows the tab.
 */
export function levelShowsDetailTab(
  tab: string,
  isShare: boolean,
  levelAllows: boolean,
  linkedTab: string,
  currentTab: string,
): boolean {
  return isShare || levelAllows || tab === linkedTab || tab === currentTab;
}

/**
 * Tells whether a black-box run shows the Code tab.
 *
 * The payload that holds the metric code arrives after the page. A tab that
 * comes late moves the tabs after it, so the row keeps its place until then.
 *
 * Args:
 *   hasMetricCode: The loaded payload holds metric code.
 *   payloadPending: The payload did not load and did not fail yet.
 *   lastTabs: The remembered tabs of this run, if there are any. They lack the
 *     Code tab only after a payload loaded without code.
 *
 * Returns:
 *   True when the tab row shows the tab.
 */
export function showsMetricCodeTab(
  hasMetricCode: boolean,
  payloadPending: boolean,
  lastTabs: readonly string[] | undefined,
): boolean {
  return hasMetricCode || (payloadPending && (lastTabs?.includes("code") ?? true));
}

/**
 * Records the block heights of the Overview or the notices for this view's next
 * loading skeleton, again whenever they change (a live run grows, a chart lands).
 */
function useRememberBlocks(hintKey: string, part: "overview" | "notices") {
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!node) return;
    let frame = 0;
    const record = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const blocks = measureOverview(node);
        // The notices are never in a closed tab, so no blocks means that they are gone.
        if (blocks || part === "notices") rememberRunShape(hintKey, { [part]: blocks });
      });
    };
    const observer = new ResizeObserver(record);
    observer.observe(node);
    for (const child of Array.from(node.children)) observer.observe(child);
    const mutations = new MutationObserver(() => {
      for (const child of Array.from(node.children)) observer.observe(child);
      record();
    });
    mutations.observe(node, { childList: true });
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      mutations.disconnect();
    };
  }, [node, hintKey, part]);
  return setNode;
}

/**
 * Records the open tab's panel height (any tab but Overview, which keeps its
 * own block-level record) for the skeleton of a deep link back to that tab.
 */
function useRememberPanel(hintKey: string, tab: string) {
  useEffect(() => {
    if (tab === "overview") return;
    const panel = document.querySelector<HTMLElement>(
      `[data-detail-tabs] > [role="tabpanel"][data-state="active"]`,
    );
    if (!panel) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = panel.getBoundingClientRect();
        if (box.height === 0) return;
        // A tab whose content carries its own top margin (Logs) starts lower.
        const first = panel.firstElementChild?.getBoundingClientRect();
        const gap = first ? Math.max(0, Math.round((first.top - box.top) * 100) / 100) : 0;
        const h = Math.round((box.height - gap) * 100) / 100;
        const panels = {
          ...runShapeHint(hintKey)?.panels,
          [tab]: { vw: window.innerWidth, gap, h },
        };
        rememberRunShape(hintKey, { panels });
      });
    });
    observer.observe(panel);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [hintKey, tab]);
}

/** Records this view's tab bar and header for its next loading skeleton. */
function RememberRunShape({ hintKey, shape }: { hintKey: string; shape: RunShape }) {
  const json = JSON.stringify(shape);
  useEffect(() => rememberRunShape(hintKey, JSON.parse(json) as RunShape), [hintKey, json]);
  return null;
}

// Treat naive ISO timestamps (no trailing tz marker) as UTC — that matches the
// backend, which stores UTC datetimes that Pydantic emits without a suffix.
// Without this, browsers in a positive UTC offset parse them as local time
// and the elapsed clock either jumps backward or stays at 0:00.
function parseTimestampMs(value: string | null | undefined): number | null {
  if (!value) return null;
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(value);
  const ms = Date.parse(hasTz ? value : `${value}Z`);
  return Number.isFinite(ms) ? ms : null;
}

// Fold a (possibly delta) detail response into the held job. Every non-stream
// field on `next` is the full current value; only progress_events / logs may be
// tails — a 0 offset (or no prior buffer) replaces, a positive offset splices
// the tail onto rows already held. Slicing at the server-echoed offset
// reconstructs the complete array even if the request cursor lagged a tick,
// which keeps views driven off the full progress_events sound.
function mergeJobDelta(
  prev: OptimizationStatusResponse | null,
  next: OptimizationStatusResponse,
): OptimizationStatusResponse {
  const po = next.progress_offset ?? 0;
  const lo = next.logs_offset ?? 0;
  // An empty tail at the end of the held buffer keeps the old array, so the
  // logs memos keyed on it don't rerun on every quiet poll.
  const progress_events =
    po > 0 && prev?.progress_events
      ? next.progress_events.length === 0 && po === prev.progress_events.length
        ? prev.progress_events
        : [...prev.progress_events.slice(0, po), ...next.progress_events]
      : next.progress_events;
  const logs =
    lo > 0 && prev?.logs
      ? next.logs.length === 0 && lo === prev.logs.length
        ? prev.logs
        : [...prev.logs.slice(0, lo), ...next.logs]
      : next.logs;
  return { ...next, progress_events, logs };
}

// Owns the 1Hz `now` tick + elapsed-time derivation in a leaf so that, while a
// job is active, the per-second re-render is confined to this clock badge rather
// than the 1200-line detail root (which would otherwise re-render the whole
// active-tab subtree — chart/grid/trajectory — every second). Mirrors the
// dashboard's LiveElapsed.tsx isolation.
function LiveElapsedBadge({
  isActive,
  startedAt,
  createdAt,
  completedAt,
  elapsedSeconds,
}: {
  isActive: boolean;
  startedAt: string | null;
  createdAt: string | null;
  completedAt: string | null;
  elapsedSeconds: number | null;
}) {
  // `now` ticks once per second only while the job is active, driving the
  // elapsed-time derivation in `liveElapsed`. Decoupling the tick from the
  // timestamp deps keeps the interval alive across polling refreshes that
  // replace identical timestamp strings.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!isActive) return;
    setNow(Date.now());
    const handle = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(handle);
  }, [isActive]);
  // Anchor on the server-computed elapsed_seconds so the live counter is
  // immune to client/server clock skew — wall-clock derivation alone can go
  // negative and stall the badge at 0:00.
  const [elapsedAnchor, setElapsedAnchor] = useState<{ ms: number; sec: number } | null>(null);
  useEffect(() => {
    if (elapsedSeconds != null && Number.isFinite(elapsedSeconds) && elapsedSeconds >= 0) {
      setElapsedAnchor({ ms: Date.now(), sec: elapsedSeconds });
    }
  }, [elapsedSeconds]);
  const liveElapsed = useMemo(() => {
    if (!isActive) {
      if (elapsedSeconds != null && elapsedSeconds > 0) {
        return formatElapsed(Math.floor(elapsedSeconds));
      }
      const start = parseTimestampMs(startedAt ?? createdAt);
      const end = parseTimestampMs(completedAt);
      if (start !== null && end !== null) {
        return formatElapsed(Math.max(0, Math.floor((end - start) / 1000)));
      }
      return formatElapsed(0);
    }
    // Take the larger of wallclock (now - started_at) and the server anchor so
    // a stale upstream `elapsed_seconds` (e.g. cached 0) doesn't reset the
    // header counter back to zero on every page reload. Anchor the wallclock on
    // started_at ONLY — never fall back to created_at here. A resumed run is
    // re-queued with started_at cleared, so between the resume click and the
    // worker re-stamping started_at the job is "active" with started_at null;
    // measuring from created_at there would fold the entire paused gap (which
    // can be hours) into the timer. With no started_at we lean on the server
    // anchor, which already measures only the live leg.
    const start = parseTimestampMs(startedAt);
    const wall = start !== null ? Math.max(0, (now - start) / 1000) : 0;
    const anchored = elapsedAnchor
      ? elapsedAnchor.sec + Math.max(0, (now - elapsedAnchor.ms) / 1000)
      : 0;
    return formatElapsed(Math.floor(Math.max(wall, anchored)));
  }, [now, isActive, startedAt, createdAt, completedAt, elapsedSeconds, elapsedAnchor]);

  return (
    <span className="flex items-center gap-1.5 tabular-nums" dir="ltr">
      <Clock className="size-3.5" />
      {liveElapsed}
    </span>
  );
}

// The app-standard copy button, tinted to the failure card's warm error
// palette so it reads as part of the card rather than a generic action.
function FailureCopyButton({ text }: { text: string }) {
  return (
    <CopyButton
      text={text}
      ariaLabel={msg("shared.code_editor.copy")}
      copiedAriaLabel={msg("shared.code_editor.copied")}
      className="-me-1 shrink-0 text-destructive/70 hover:bg-destructive/10 hover:text-destructive"
    />
  );
}

/**
 * Decides which header actions the run page shows, and counts them for the
 * loading skeleton.
 */
export function runHeaderActions({
  job,
  source,
  isShare,
  shareCanInteract,
}: {
  job: Pick<
    OptimizationStatusResponse,
    "status" | "stop_reason" | "effective_role" | "pausable" | "resumable"
  >;
  source: ApiSource;
  isShare: boolean;
  shareCanInteract: boolean;
}) {
  const isActive = ACTIVE_STATUSES.has(job.status);
  const isTerminal = TERMINAL_STATUSES.has(job.status);
  // Effective role on the normal (non-share) route. null = the caller's own run
  // or an owner-tier grant (full control); "editor"/"viewer" = a member reached
  // it via sharing. Mutations gate on this so a viewer can't cancel/delete/manage.
  const effectiveRole = job.effective_role ?? null;
  const canEditRun = effectiveRole == null || effectiveRole === "editor";
  // Delete calls a local-only route, so a hosted run hides it.
  const canDeleteRun = effectiveRole == null && source === "local";
  // Clone and Retry open the local submit form, which cannot read a hosted run.
  // Resume calls the run's own source, so it stays for hosted runs.
  const canClone = source === "local";
  // Sharing is owner-only: members (even editors) can't invite, change roles,
  // or set general access. null = the owner's own run / admin / co-owner.
  // Never on the public /share/<token> route: there the job is seeded from
  // shareData and carries no effective_role, so it would read as owner-level
  // and leak the management controls to viewers (even anonymous visitors).
  const canManageShare = !isShare && effectiveRole == null;
  const canRestart =
    canEditRun &&
    (job.status === "failed" || job.status === "cancelled" || job.status === "paused") &&
    !isBudgetPause(job);
  const showResume = canRestart && !!job.resumable;
  const showRetry = canRestart && !job.resumable && canClone;
  // A paused run has no worker, but the cancel route still cancels it (SKY-800),
  // so Cancel stays for a manual pause and a budget pause alike. A share view
  // carries no effective_role, so it would read as owner-level: never there.
  const canCancel = !isShare && canEditRun && (isActive || job.status === "paused");
  const canPause = !isShare && canEditRun && isActive && !!job.pausable;
  // The phone shell keeps only share and cancel; a share view has just the
  // clone button, on wide screens, and otherwise no action row.
  const headerActionCounts = isShare
    ? { wide: shareCanInteract ? 1 : null, phone: null }
    : {
        wide:
          Number(canManageShare) +
          Number(canClone) +
          Number(showResume || showRetry) +
          Number(canPause) +
          Number(canCancel) +
          Number(canDeleteRun && isTerminal),
        phone: Number(canManageShare) + Number(canCancel),
      };
  return {
    canEditRun,
    canDeleteRun,
    canClone,
    canManageShare,
    showResume,
    showRetry,
    canCancel,
    canPause,
    headerActionCounts,
  };
}

/** The run page's Cancel button: cancels an active or paused run. */
export function CancelRunButton({
  id,
  source,
  onCancelled,
}: {
  id: string;
  source: ApiSource;
  onCancelled: () => void;
}) {
  const handleCancel = async () => {
    try {
      await cancelJob(id, source);
      toast.success(msg("optimization.cancel.sent"));
      window.dispatchEvent(new Event("optimizations-changed"));
      onCancelled();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("optimization.cancel.failed")));
    }
  };
  return (
    <TooltipButton tooltip={msg("auto.app.optimizations.id.page.5")}>
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-destructive hover:bg-destructive/10 hover:text-destructive"
        onClick={handleCancel}
        aria-label={msg("auto.app.optimizations.id.page.literal.5")}
      >
        <Square className="size-4" />
      </Button>
    </TooltipButton>
  );
}

export function OptimizationDetailView({
  shareData,
  source = "local",
  initial,
}: {
  shareData?: SharedOptimizationData;
  /** Where the run lives, as the gate resolved it; a hosted run reads through the hosted proxy. */
  source?: ApiSource;
  /** The run as the gate just read it, so the page does not read it a second time. */
  initial?: { job: OptimizationStatusResponse; edits: EditsInRows };
} = {}) {
  const params = useParams<{ id?: string; token?: string }>();
  const isShare = !!shareData;
  const id = shareData?.optimization_id ?? (params.id as string);
  // The /share/[token] route carries the capability token in the URL; the
  // clone-with-token path needs it. shareData itself omits it.
  const shareToken = params.token ?? null;
  const shareRole = shareData?.role ?? null;
  // Cloning is viewer+ (it makes the caller's own copy, no spend).
  const shareCanInteract = isShare && shareRole != null;
  const router = useRouter();
  const searchParams = useSearchParams();
  const pathname = usePathname();
  // The tab lives in the URL, so each switch is a history entry and Back and
  // Forward step through tabs like the desktop app's other navigation.
  const detailTab = requestedDetailTab(searchParams.get("tab"));
  // The tab the page first opened on, kept after later clicks change ?tab=.
  const [linkedDetailTab] = useState(detailTab);
  // router.push re-renders the page segment on the server when the query
  // changes. Next syncs useSearchParams with pushState, so a tab click stays
  // on the client.
  const setDetailTab = useCallback(
    (tab: string) => {
      if (tab === detailTab) return;
      window.history.pushState(null, "", detailTabHref(pathname, searchParams.toString(), tab));
    },
    [detailTab, pathname, searchParams],
  );
  // Phones get the view-first subset: Overview, Best version, Logs, Usage and
  // cost. Data/Code/LM activity/Config are desk work; a deep link to one of
  // those tabs lands on Overview instead of an empty pane.
  const isPhone = useIsPhone();
  const activeDetailTab = shownDetailTab(detailTab, isPhone);
  const surfaceLevel = useExperienceLevel();
  const levelTabGate = detailTabGate(surfaceLevel);

  // Public read-only share view: seed from props; never call authed endpoints.
  const skipNetwork = isShare;

  // The NextAuth session resolves asynchronously on the client. Without this
  // gate the first getJob() fires before setApiAuthToken() runs, returns 401,
  // and flashes the "not found" UI until SSE/poll refetches a few seconds
  // later with the token now in place.
  const { status: sessionStatus } = useSession();
  const authReady = isShare || sessionStatus === "authenticated";
  const { copied: runIdCopied, copy: copyRunId } = useCopyToClipboard();

  const [loadedJob, setJob] = useState<OptimizationStatusResponse | null>(initial?.job ?? null);
  // A rename in the sidebar shows here at once, and goes back here too when it fails.
  const [editsInJob, setEditsInJob] = useState(initial?.edits ?? NO_EDITS_IN_ROWS);
  const edits = runEdits.useEdits();
  const job = useMemo(
    () =>
      loadedJob &&
      runEdits.show([loadedJob], editsInJob, () => (source === "hosted" ? null : id))[0]!,
    [loadedJob, editsInJob, edits, source, id],
  );
  // Opening a run shared with the caller shows it in Shared with me again if
  // they hid it there.
  const memberRole = isShare ? shareRole : (job?.effective_role ?? null);
  useEffect(() => {
    if (memberRole !== "viewer" && memberRole !== "editor") return;
    void unhideSharedItem("optimizations", id, source).catch(() => {});
  }, [memberRole, id, source]);
  const [payload, setPayload] = useState<OptimizationPayloadResponse | null>(null);
  const [payloadSettled, setPayloadSettled] = useState(false);
  const shapeHint = useRunShapeHint(id);
  const [loading, setLoading] = useState(!initial);
  const [error, setError] = useState<string | null>(null);

  // Funnel milestone: the user has seen a finished run's results. Once per
  // run per mount — the poll re-renders, and a run that finishes while open
  // counts the moment it flips to success.
  const resultsViewedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!id || job?.status !== "success" || resultsViewedFor.current === id) return;
    resultsViewedFor.current = id;
    track(TelemetryEvent.ResultsViewed, {
      optimization_type: job.optimization_type,
      shared: isShare,
    });
  }, [id, isShare, job?.status, job?.optimization_type]);
  // Re-run mints a brand-new run per call, so guard against a double-click
  // firing two retries (and creating two duplicate runs).
  const [resuming, setResuming] = useState(false);
  const [pausing, setPausing] = useState(false);

  // Seed the read-only share view from the public composite; no fetching.
  useEffect(() => {
    if (!shareData) return;
    setJob(shareData.status);
    setPayload({
      optimization_type: shareData.status.optimization_type,
      payload: shareData.payload,
    } as unknown as OptimizationPayloadResponse);
    setLoading(false);
  }, [shareData]);

  const overviewRef = useRememberBlocks(id, "overview");
  const noticesRef = useRememberBlocks(id, "notices");

  // Hoisted so the memos below depend on a plain local — the React Compiler lint
  // can't equate an inferred `job.logs` path with a `job?.logs` dependency
  // literal, which would skip optimizing the whole component.
  const fetchedLogs = job?.logs;
  // Rows the live log stream delivered since the last fetch. Kept apart from
  // job.logs because fetchJob's delta cursor counts the fetched rows only.
  const [liveLogs, setLiveLogs] = useState<OptimizationLogEntry[]>([]);
  const fetchedLogsRef = useRef(fetchedLogs);
  useEffect(() => {
    fetchedLogsRef.current = fetchedLogs;
    if (fetchedLogs) setLiveLogs((cur) => pruneLiveLogs(fetchedLogs, cur));
  }, [fetchedLogs]);
  const hasJob = !!job;
  const jobRunning = !!job && !TERMINAL_STATUSES.has(job.status);
  const tabActive = useTabActive();
  // The server ends the run stream here. A paused run keeps it open, so another
  // tab's resume shows up.
  const runOver = !!job && job.status !== "paused" && TERMINAL_STATUSES.has(job.status);
  // Each open stream holds one connection, and over HTTP/1.1 the browser has only
  // six for the API. Off the Logs tab the status stream keeps job.logs current.
  const logStreamStatus = useRunLogStream(
    !skipNetwork && authReady && hasJob && jobRunning && tabActive && activeDetailTab === "logs"
      ? apiUrl(`/optimizations/${encodeURIComponent(id)}/logs/stream`, source)
      : "",
    () => maxLogId(fetchedLogsRef.current),
    // A stream that opens again resumes after the last row it got, so it can repeat
    // rows that a fetch delivered.
    (entries) => setLiveLogs((cur) => mergeLiveLogs(cur, entries)),
  );
  const jobLogs = useMemo(
    () => (fetchedLogs ? mergeLiveLogs(fetchedLogs, liveLogs) : undefined),
    [fetchedLogs, liveLogs],
  );
  // Quota rows the first load already held stay silent.
  const oldQuotaIdsRef = useRef<Set<OptimizationLogEntry["id"]> | null>(null);
  const quotaToastShownRef = useRef(false);
  useEffect(() => {
    if (skipNetwork || !jobLogs || quotaToastShownRef.current) return;
    const quotaIds = jobLogs.filter((l) => l.event === QUOTA_FULL_EVENT).map((l) => l.id);
    const oldIds = (oldQuotaIdsRef.current ??= new Set(quotaIds));
    if (quotaIds.every((quotaId) => oldIds.has(quotaId))) return;
    quotaToastShownRef.current = true;
    toast.warning(msg("optimizations.logs.quota_full_toast"), {
      toastId: "run-log-quota-full",
    });
    window.dispatchEvent(new Event(STORAGE_CHANGED_EVENT));
  }, [jobLogs, skipNetwork]);

  const jobRef = useRef(job);
  // Serialize refetches: delta tails must be applied in arrival order, so an
  // overlapping fetch (an SSE tick racing the 5s poll) is skipped rather than
  // risk interleaving. The continuous SSE + poll re-trigger within a tick, so
  // dropping a concurrent call costs nothing.
  const fetchingRef = useRef(false);
  const fetchJob = useCallback(async () => {
    if (fetchingRef.current) return;
    fetchingRef.current = true;
    const saved = runEdits.savedNow();
    try {
      // Send what we already hold so the server can return just the newer tail
      // of progress_events / logs instead of the whole (growing) history. First
      // load has no prior buffer → full fetch.
      const prev = jobRef.current;
      const cursor = prev
        ? {
            sinceProgress: prev.progress_events?.length ?? 0,
            sinceLog: prev.logs?.length ?? 0,
          }
        : undefined;
      const data = await getJob(id, cursor, source);
      rememberRunKind(id, data.optimization_type);
      setJob((cur) => mergeJobDelta(cur, data));
      setEditsInJob(saved);
      setError(null);
    } catch (err) {
      console.warn("OptimizationDetailView: getJob failed", err);
      // A transient failure (timeout/blip while the backend is busiest —
      // e.g. spawning validation subprocesses right after submit) must not
      // replace an already-loaded run with the "wasn't found" page; the
      // SSE/poll loop retries within seconds and self-heals. Only a first
      // load with nothing to show gets the error copy.
      if (!jobRef.current) {
        setError(
          formatMsg("auto.app.optimizations.id.page.template.1", { p1: TERMS.optimization }),
        );
      }
    } finally {
      setLoading(false);
      fetchingRef.current = false;
    }
  }, [id, source]);

  useEffect(() => {
    if (skipNetwork) return;
    if (!authReady) return;
    let current = true;
    setPayloadSettled(false);
    getOptimizationPayload(id, source)
      .then((data) => {
        if (current) setPayload(data);
      })
      .catch(() => {})
      .finally(() => {
        if (current) setPayloadSettled(true);
      });
    return () => {
      current = false;
    };
  }, [id, source, skipNetwork, authReady]);

  useEffect(() => {
    jobRef.current = job;
  }, [job]);
  const lastCountsRef = useRef({ logs: 0, progress: 0 });
  // Black-box runs log sparingly (sandbox open, install, agent run, scorer
  // phases) yet can go many minutes between progress events, so a coalesced
  // fetch on log growth keeps the Logs tab moving while a sandbox is being
  // provisioned instead of freezing until the next progress tick. While the
  // log stream is live it already delivers those rows, so the fetch only has
  // to refresh what no stream carries (pausable) and can wait much longer.
  const logFetchRef = useRef<{ timer: number; delay: number } | null>(null);
  const cancelLogFetch = useCallback(() => {
    if (logFetchRef.current) window.clearTimeout(logFetchRef.current.timer);
    logFetchRef.current = null;
  }, []);
  const scheduleLogFetch = useCallback(
    (delay: number) => {
      // A shorter wait replaces a longer one, never the reverse.
      if (logFetchRef.current && logFetchRef.current.delay <= delay) return;
      cancelLogFetch();
      const timer = window.setTimeout(() => {
        logFetchRef.current = null;
        void fetchJob();
      }, delay);
      logFetchRef.current = { timer, delay };
    },
    [cancelLogFetch, fetchJob],
  );
  // The long wait holds only while the log stream is live. A run that ended
  // gets its last fetch from the status change, so a waiting one is dropped.
  useEffect(() => {
    if (!jobRunning) cancelLogFetch();
    else if (logStreamStatus !== "live" && logFetchRef.current) {
      scheduleLogFetch(BLACKBOX_LOG_FETCH_DELAY_MS);
    }
  }, [jobRunning, logStreamStatus, cancelLogFetch, scheduleLogFetch]);
  useEffect(() => cancelLogFetch, [cancelLogFetch]);

  useEffect(() => {
    if (skipNetwork) return;
    if (!authReady) return;
    // The gate already read this run.
    if (jobRef.current?.optimization_id === id) return;
    void fetchJob();
  }, [id, skipNetwork, authReady, fetchJob]);

  useStreamWithPollFallback({
    url: skipNetwork ? "" : apiUrl(`/optimizations/${encodeURIComponent(id)}/stream`, source),
    // An ended run stays enabled in a hidden tab: its stream is closed already,
    // and turning it off and on would open it again on each return.
    enabled: !skipNetwork && authReady && (tabActive || runOver),
    onMessage: (event) => {
      try {
        const sseData = JSON.parse(event.data);
        const logCount = sseData.log_count ?? 0;
        const progressCount = sseData.progress_count ?? 0;
        const prev = lastCountsRef.current;
        const progressed = progressCount > prev.progress;
        const statusChanged = sseData.status !== jobRef.current?.status;
        lastCountsRef.current = { logs: logCount, progress: progressCount };
        // During an active run the sandbox writes log lines continuously, so a
        // gate that re-fetches on every `log_count` bump re-downloads the full
        // (growing) progress_events+logs payload ~every tick — and since the
        // backend ETag is keyed on those counts, the 304 fast-path can never
        // fire. Re-fetch only when progress advances (the run's progress events
        // drive the trajectory and score views) or the status changes; for
        // logs-only bumps, patch the lightweight live fields in place. The Logs
        // tab catches up on the next progress tick and a terminal status always
        // triggers a final full fetch. Black-box jobs also coalesce a fetch on
        // log growth, a slow one while the log stream is live: see
        // scheduleLogFetch.
        if (progressed || statusChanged) {
          void fetchJob();
        } else {
          if (logCount > prev.logs && jobRef.current?.optimization_type === "blackbox") {
            scheduleLogFetch(
              logStreamStatus === "live" ? LIVE_LOG_FETCH_DELAY_MS : BLACKBOX_LOG_FETCH_DELAY_MS,
            );
          }
          setJob((p) =>
            p
              ? {
                  ...p,
                  status: sseData.status ?? p.status,
                  message: sseData.message ?? p.message,
                  latest_metrics: sseData.latest_metrics ?? p.latest_metrics,
                  stop_reason: sseData.stop_reason ?? p.stop_reason,
                  result_availability: sseData.result_availability ?? p.result_availability,
                  terminal_evidence: sseData.terminal_evidence ?? p.terminal_evidence,
                  execution_budget: sseData.execution_budget ?? p.execution_budget,
                  recovery: sseData.recovery === undefined ? p.recovery : sseData.recovery,
                }
              : p,
          );
        }
      } catch {
        void fetchJob();
      }
    },
    events: { done: () => void fetchJob() },
    closeOnEvents: ["done"],
    poll: () => void fetchJob(),
    pollIntervalMs: 5000,
    shouldStopPolling: () => !!jobRef.current && TERMINAL_STATUSES.has(jobRef.current.status),
    // Stream auth failed even after a token refresh — re-fetch through the
    // self-healing request() path so a still-bad token surfaces the existing
    // error banner instead of the page silently freezing on stale data.
    onAuthError: () => void fetchJob(),
  });

  useEffect(() => {
    if (skipNetwork) return;
    const onUpdated = (e: Event) => {
      const { optimizationId } = (e as CustomEvent).detail;
      if (optimizationId === id) void fetchJob();
    };
    window.addEventListener("optimization-updated", onUpdated);
    return () => {
      window.removeEventListener("optimization-updated", onUpdated);
    };
  }, [id, fetchJob, skipNetwork]);

  const handleRetry = () => {
    if (skipNetwork) return;
    router.push(`/submit?clone=${id}`);
  };

  const handleResume = async () => {
    if (skipNetwork || resuming) return;
    setResuming(true);
    try {
      await resumeJob(id, source);
      toast.success(msg("optimization.resume.success"));
      window.dispatchEvent(new Event("optimizations-changed"));
      // Resume continues the same run in place — refresh this view rather than
      // navigating to a new id.
      void fetchJob();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("optimization.resume.failed")));
    } finally {
      setResuming(false);
    }
  };

  const handlePause = async () => {
    if (skipNetwork || pausing) return;
    setPausing(true);
    try {
      await pauseJob(id, source);
      toast.success(msg("optimization.pause.success"));
      window.dispatchEvent(new Event("optimizations-changed"));
      // Pause suspends the same run in place — refresh this view rather than navigating.
      void fetchJob();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("optimization.pause.failed")));
    } finally {
      setPausing(false);
    }
  };

  const metrics = job?.latest_metrics ?? {};

  const blackboxScorer = payload?.payload?.scorer as { metric_code?: string } | undefined;
  const blackboxWorkspace = payload?.payload?.workspace as { metric_code?: string } | undefined;
  const metricCode =
    (payload?.payload?.metric_code as string) ??
    blackboxWorkspace?.metric_code ??
    blackboxScorer?.metric_code ??
    null;
  const payloadPending = !skipNetwork && !payloadSettled;
  const payloadWait = useWait({
    key: "run-payload",
    active: payloadPending && authReady,
    failed: !payload,
  });
  // Without its data the open panel is a bone or the Overview, not a panel to remember.
  const panelMissing =
    (activeDetailTab === "code" && !metricCode) || (activeDetailTab === "config" && payloadPending);
  useRememberPanel(
    id,
    loading || !authReady || !job || panelMissing ? "overview" : activeDetailTab,
  );

  const payloadRecipe = payload?.payload?.recipe as string | undefined;
  const runRepo = (payload?.payload?.target as { repo?: { provider?: unknown; path?: string } } | undefined)?.repo;
  const localRepo = runRepo?.provider === "local" ? runRepo : null;

  // Black-box runs announce each scored version as a candidate event rather
  // than a GEPA log line, so the chart reads the newest lane's candidates.
  const jobIsBlackbox = job?.optimization_type === "blackbox";
  const jobProgressEvents = job?.progress_events;
  const blackboxCandidates = useMemo(
    () => (jobIsBlackbox ? extractCandidates(scopeToLatestLane(jobProgressEvents ?? [])) : []),
    [jobIsBlackbox, jobProgressEvents],
  );
  const jobBlackboxResult = job?.blackbox_result;
  const jobMinimizes = useMemo(
    () =>
      minimizesRun({
        blackbox_result: jobBlackboxResult ?? null,
        progress_events: jobProgressEvents ?? [],
      }),
    [jobBlackboxResult, jobProgressEvents],
  );
  const scoreDecimals = useMemo(
    () =>
      runScoreDecimals({ progress_events: jobProgressEvents, blackbox_result: jobBlackboxResult }),
    [jobProgressEvents, jobBlackboxResult],
  );
  const scorePoints = useMemo(
    () => (jobIsBlackbox ? extractBlackboxScorePoints(blackboxCandidates, jobMinimizes) : []),
    [jobIsBlackbox, blackboxCandidates, jobMinimizes],
  );

  // A schedule set up in the submit wizard stays on its run when the run fails,
  // so that run still shows the tab to explain why it never started.
  const jobStatus = job?.status;
  const jobId = job?.optimization_id;
  const endedRun = jobStatus === "failed" || jobStatus === "cancelled" || jobStatus === "stopped";
  // Null until the answer is here.
  const [endedRunHasPlan, setEndedRunHasPlan] = useState<boolean | null>(null);
  useEffect(() => {
    if (!endedRun || !jobIsBlackbox || !jobId || skipNetwork) {
      setEndedRunHasPlan(false);
      return;
    }
    let cancelled = false;
    getContinuousState(jobId, source)
      .then((state) => {
        if (!cancelled) setEndedRunHasPlan(state.plan != null);
      })
      .catch(() => {
        if (!cancelled) setEndedRunHasPlan(false);
      });
    return () => {
      cancelled = true;
    };
  }, [endedRun, jobIsBlackbox, jobId, skipNetwork, source]);

  const isActive = job ? ACTIVE_STATUSES.has(job.status) : false;
  const startedAt = job?.started_at ?? null;
  const createdAt = job?.created_at ?? null;
  const completedAt = job?.completed_at ?? null;
  const elapsedSeconds = job?.elapsed_seconds ?? null;

  if (loading || !authReady) {
    return <OptimizationDetailSkeleton />;
  }

  if (error || !job) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[60dvh] gap-4">
        <XCircle className="size-12 text-destructive" />
        <p className="text-lg text-muted-foreground">
          {error ??
            formatMsg("auto.app.optimizations.id.page.template.2", { p1: TERMS.optimization })}
        </p>
      </div>
    );
  }

  const isTerminal = TERMINAL_STATUSES.has(job.status);
  const effectiveRole = job.effective_role ?? null;
  const {
    canEditRun,
    canDeleteRun,
    canClone,
    canManageShare,
    showResume,
    showRetry,
    canCancel,
    canPause,
    headerActionCounts,
  } = runHeaderActions({ job, source, isShare, shareCanInteract });
  // Share banner: surface the caller's granted tier whenever they're NOT the
  // owner — both the public /share link and an explicit member grant. "viewer"
  // maps to the viewer tier, "editor" to the editor tier. null / "owner" is the
  // owner's own view (or admin/co-owner) and gets no banner.
  const callerRole = isShare ? shareRole : effectiveRole;
  const sharedTier = callerRole === "editor" ? "editor" : callerRole === "viewer" ? "viewer" : null;
  const sharedByOwner = isShare ? shareData?.owner : job.username;
  // /storage lists the local account's storage, which has no hosted view.
  const showStorageLink = source === "local" && (job.stored_bytes ?? 0) > 0;
  // The level trims desk tabs, but a deep link to one still opens it: the
  // linked tab is kept rather than stranding the link on Overview.
  const levelShowsTab = (tab: string) =>
    levelShowsDetailTab(tab, isShare, levelTabGate(tab), linkedDetailTab, detailTab);
  const showLogsTab = levelShowsTab("logs");
  const showBestVersionTab = jobIsBlackbox && !!job.blackbox_result;
  // A remote-scorer black-box run has no code to show at all.
  const showCodeTab =
    (!jobIsBlackbox || showsMetricCodeTab(!!metricCode, payloadPending, shapeHint?.tabIds)) &&
    levelShowsTab("code");
  // Only a loaded payload proves that a run has no code. A failed request, or a
  // level that hides the tab, must not make the next visit expect none.
  const rememberCodeTab =
    !jobIsBlackbox || showsMetricCodeTab(!!metricCode, !payload, shapeHint?.tabIds);
  const openTab = openDetailTab(activeDetailTab, showCodeTab);
  const showConfigTab = levelShowsTab("config");
  // Usage reads the run's billing records, which only an authenticated viewer can fetch.
  // The billing reads behind it have no hosted route.
  const showUsageTab = !skipNetwork && source === "local";
  const showReplay = canReplay(skipNetwork, source, sharedTier);
  // Continuous optimization starts from the owner's own successful repository
  // run; the backend still decides whether this run can carry a plan.
  const showContinuousTab =
    !skipNetwork &&
    jobIsBlackbox &&
    (job.status === "success" ||
      // Until the plan is read, the tab stays as the last visit showed it.
      (endedRunHasPlan ?? (endedRun && (shapeHint?.tabIds?.includes("continuous") ?? false))));
  const payloadBone = (tab: string) => (
    <div className="relative">
      <SkeletonStatus>
        <TabBodyBone tab={tab} shape={shapeHint} optimizationId={id} />
      </SkeletonStatus>
      <WaitProgress floating wait={payloadWait} label={msg("agent_run.loading")} />
    </div>
  );
  const tabIdsWith = (codeTab: boolean) => [
    "overview",
    ...(showBestVersionTab ? ["best"] : []),
    ...(codeTab ? ["code"] : []),
    ...(showLogsTab ? ["logs"] : []),
    ...(showUsageTab ? ["usage"] : []),
    ...(showContinuousTab ? ["continuous"] : []),
    ...(showConfigTab ? ["config"] : []),
  ];
  const tabIds = tabIdsWith(showCodeTab);

  return (
    <div className="space-y-6 pb-12">
      {sharedTier && <RunAccessBanner tier={sharedTier} owner={sharedByOwner} />}
      <FadeIn direction="none" delay={0.1}>
        <div className="rounded-xl border border-border/40 bg-card p-4 sm:p-5">
          <div className="flex flex-wrap items-start justify-between gap-4 sm:flex-nowrap">
            <div className="space-y-2 min-w-0 sm:flex-1">
              <div className="flex flex-col items-start gap-1.5">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <StatusBadge
                    status={job.status}
                    label={trafficStop(job) ? msg("artifacts.job.status.stopped") : undefined}
                  />
                </div>
                {job.name && (
                  <h2
                    className="text-lg sm:text-xl font-bold tracking-tight text-balance"
                    dir="auto"
                  >
                    {job.name}
                  </h2>
                )}
              </div>
              {job.description && (
                <p className="flex items-start gap-1.5 text-sm text-muted-foreground leading-relaxed">
                  <TextAlignLeft className="mt-1 size-3.5 shrink-0" aria-hidden="true" />
                  <span className="text-balance" dir="auto">
                    {job.description}
                  </span>
                </p>
              )}
              <button
                type="button"
                className="inline-flex max-w-full cursor-pointer items-center gap-1.5 rounded-sm text-muted-foreground press hover:text-primary focus-visible:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none"
                aria-label={formatMsg("auto.app.optimizations.id.page.template.3", {
                  p1: TERMS.optimization,
                })}
                title={formatMsg("auto.app.optimizations.id.page.template.3", {
                  p1: TERMS.optimization,
                })}
                onClick={async () => {
                  if (await copyRunId(job.optimization_id)) notifyCopied();
                }}
              >
                <IconSwap id={runIdCopied ? "copied" : "id"}>
                  {runIdCopied ? (
                    <DrawnCheck className="size-3.5" />
                  ) : (
                    <Hash className="size-3.5" aria-hidden="true" />
                  )}
                </IconSwap>
                <code
                  className="wrap-anywhere text-left font-mono text-xs rtl:text-right"
                  dir="ltr"
                >
                  {/* Inline padding grows the target to 24px without a taller row. */}
                  <span className="py-[5px]">
                    {/* A long id breaks between its groups, not inside one. */}
                    {job.optimization_id.split("-").map((group, i) => (
                      <Fragment key={i}>
                        {i > 0 && (
                          <>
                            -<wbr />
                          </>
                        )}
                        {group}
                      </Fragment>
                    ))}
                  </span>
                </code>
              </button>
              <div className="flex items-center gap-3 flex-wrap text-sm text-muted-foreground [&>:focus-visible]:rounded-sm [&>:focus-visible]:ring-2 [&>:focus-visible]:ring-ring">
                {jobIsBlackbox ? (
                  <span className="flex items-center gap-1.5">
                    <CubeTransparent className="size-3.5" />
                    {msg("optimization.blackbox.badge")}
                  </span>
                ) : null}
                <LiveElapsedBadge
                  isActive={isActive}
                  startedAt={startedAt}
                  createdAt={createdAt}
                  completedAt={completedAt}
                  elapsedSeconds={elapsedSeconds}
                />
                {showStorageLink &&
                  !isPhone &&
                  // The Mac's own data has no /storage page (SKY-1187), so the size is plain text.
                  (isLocalMode() ? (
                    <span
                      title={msg("optimization.storage_label")}
                      dir="ltr"
                      className="flex items-center gap-1.5 tabular-nums"
                    >
                      <HardDrive className="size-3.5" />
                      {formatBytes(job.stored_bytes ?? 0)}
                    </span>
                  ) : (
                    <Link
                      href="/storage"
                      title={msg("optimization.storage_label")}
                      dir="ltr"
                      className="-my-[3px] flex min-h-[24px] items-center gap-1.5 tabular-nums press hover:text-foreground any-pointer-coarse:my-0"
                    >
                      <HardDrive className="size-3.5" />
                      {formatBytes(job.stored_bytes ?? 0)}
                    </Link>
                  ))}
                <RunCostChip
                  details={job.blackbox_result?.details}
                  budget={job.execution_budget ?? job.terminal_evidence?.execution_budget}
                  running={isActive}
                  onOpen={showUsageTab ? () => setDetailTab("usage") : undefined}
                />
              </div>
            </div>
            {!isShare && (
              <div className="flex w-full flex-wrap items-center justify-end gap-1 sm:w-auto sm:shrink-0 sm:flex-nowrap sm:gap-2">
                {canManageShare && (
                  <ShareDialog optimizationId={job.optimization_id} source={source} />
                )}
                {!isPhone && canClone && (
                  <TooltipButton tooltip={msg("auto.app.optimizations.id.page.4")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => router.push(`/submit?clone=${job.optimization_id}`)}
                      aria-label={msg("auto.app.optimizations.id.page.literal.4")}
                    >
                      <CopySimple className="size-4" />
                    </Button>
                  </TooltipButton>
                )}
                {!isPhone && showResume && (
                  <TooltipButton tooltip={msg("optimization.resume_tooltip")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={handleResume}
                      disabled={resuming}
                      aria-label={msg("optimization.resume")}
                    >
                      {/* Mirror the triangle to point in the reading direction — left in RTL, right in LTR. */}
                      {resuming ? (
                        <Spinner name="run-resume" className="size-4" idle={<Play className={`size-4${getActiveDir() === "rtl" ? " -scale-x-100" : ""}`} />} />
                      ) : (
                        <Play
                          className={`size-4${getActiveDir() === "rtl" ? " -scale-x-100" : ""}`}
                        />
                      )}
                    </Button>
                  </TooltipButton>
                )}
                {!isPhone && showRetry && (
                  <TooltipButton tooltip={msg("optimization.configure_new.tooltip")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={handleRetry}
                      aria-label={msg("optimization.configure_new.label")}
                    >
                      <ArrowClockwise className="size-4" />
                    </Button>
                  </TooltipButton>
                )}
                {!isPhone && canPause && (
                  <TooltipButton tooltip={msg("optimization.pause_tooltip")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={handlePause}
                      disabled={pausing}
                      aria-label={msg("optimization.pause")}
                    >
                      {pausing ? <Spinner name="run-pause" size="sm" idle={<Pause className="size-4" />} /> : <Pause className="size-4" />}
                    </Button>
                  </TooltipButton>
                )}
                {canCancel && (
                  <CancelRunButton id={id} source={source} onCancelled={() => void fetchJob()} />
                )}
                {!isPhone && canDeleteRun && isTerminal && (
                  <DeleteJobDialog
                    optimizationId={job.optimization_id}
                    onDeleted={() => router.push("/")}
                  />
                )}
              </div>
            )}
            {shareCanInteract && !isPhone && (
              <div className="flex w-full items-center justify-end gap-2 sm:w-auto sm:shrink-0">
                <TooltipButton tooltip={msg("share.clone_tooltip")}>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() =>
                      router.push(
                        shareToken
                          ? `/submit?clone=${job.optimization_id}&shareToken=${encodeURIComponent(shareToken)}`
                          : `/submit?clone=${job.optimization_id}&public=1`,
                      )
                    }
                    aria-label={msg("share.clone")}
                  >
                    <CopySimple className="size-4" />
                  </Button>
                </TooltipButton>
              </div>
            )}
          </div>
        </div>
      </FadeIn>

      <div ref={noticesRef} className="space-y-6 empty:hidden">
        <RunLifecycleNotice
          job={job}
          source={source}
          canEdit={canEditRun && !skipNetwork}
          onBudgetChanged={() => {
            window.dispatchEvent(new Event("optimizations-changed"));
            void fetchJob();
          }}
        />

        {job.status === "failed" && (job.message || (metrics.error as string)) && (
          <FadeIn direction="none" delay={0.15}>
            <div className="rounded-xl border border-destructive/20 bg-destructive/[0.04] p-5">
              <div className="flex items-center gap-3">
                <span className="flex size-9 shrink-0 items-center justify-center bg-destructive/10 text-destructive">
                  <XCircle className="size-5" />
                </span>
                <p className="min-w-0 flex-1 text-sm font-semibold text-foreground">
                  {msg("auto.app.optimizations.id.page.6")}
                </p>
              </div>
              <div className="mt-3 rounded-lg border border-destructive/15 bg-destructive/[0.035] px-3.5 py-2.5">
                <div className="flex items-start gap-2" dir="ltr">
                  <div className="min-w-0 flex-1">
                    <pre
                      className="text-xs text-foreground/85 whitespace-pre-wrap break-words font-mono leading-relaxed"
                      dir="ltr"
                    >
                      {linkifyMessage(
                        job.message ?? "",
                        "underline decoration-destructive/40 underline-offset-2 hover:decoration-destructive transition-colors",
                      )}
                    </pre>
                    {typeof metrics.error === "string" && !job.message?.includes(metrics.error) && (
                      <pre
                        className="text-xs text-foreground/85 whitespace-pre-wrap break-words font-mono leading-relaxed mt-2 border-t border-destructive/15 pt-2"
                        dir="ltr"
                      >
                        {linkifyMessage(
                          String(metrics.error),
                          "underline decoration-destructive/40 underline-offset-2 hover:decoration-destructive transition-colors",
                        )}
                      </pre>
                    )}
                  </div>
                  <FailureCopyButton
                    text={[
                      job.message ?? "",
                      typeof metrics.error === "string" && !job.message?.includes(metrics.error)
                        ? String(metrics.error)
                        : "",
                    ]
                      .filter(Boolean)
                      .join("\n")}
                  />
                </div>
              </div>
            </div>
          </FadeIn>
        )}
      </div>

      {(() => {
        const tabCls =
          "relative min-h-[44px] shrink-0 flex-none px-2.5 sm:px-4 py-2.5 rounded-none border-b-2 border-transparent text-foreground/70 hover:text-foreground data-[state=active]:font-medium data-[state=active]:text-primary data-[state=active]:bg-transparent data-[state=active]:border-transparent data-[state=active]:shadow-none transition-all duration-200 text-xs sm:text-sm";
        const pingActive = isActive;
        return (
          <Tabs value={openTab} onValueChange={setDetailTab} data-detail-tabs="">
            <RememberRunShape
              hintKey={id}
              shape={{
                name: job.name ?? null,
                description: job.description ?? null,
                costChip:
                  runCostCents(
                    job.blackbox_result?.details,
                    job.execution_budget ?? job.terminal_evidence?.execution_budget,
                    isActive,
                  ) != null,
                storageLink: showStorageLink,
                access: sharedTier ? { tier: sharedTier, owner: sharedByOwner ?? null } : null,
                actions: headerActionCounts,
                tabs:
                  1 +
                  Number(showConfigTab) +
                  Number(showBestVersionTab) +
                  Number(showCodeTab) +
                  Number(showLogsTab) +
                  Number(showUsageTab) +
                  Number(showContinuousTab),
                phoneTabs:
                  1 + Number(showBestVersionTab) + Number(showLogsTab) + Number(showUsageTab),
                tabIds: tabIdsWith(rememberCodeTab),
              }}
            />
            <DetailTabsList activeTab={openTab} tabIds={tabIds}>
              <TabsTrigger value="overview" className={tabCls}>
                {openTab === "overview" && <DetailTabUnderline />}
                <TrendUp className="size-3.5" />
                {msg("auto.app.optimizations.id.page.14")}
                {pingActive && <PingDot className="ms-1" />}
              </TabsTrigger>
              {showBestVersionTab && (
                <TabsTrigger value="best" className={tabCls}>
                  {openTab === "best" && <DetailTabUnderline />}
                  <Package className="size-3.5" />
                  {msg("optimization.artifact.tab")}
                </TabsTrigger>
              )}
              {!isPhone && showCodeTab && (
                <TabsTrigger value="code" className={tabCls}>
                  {openTab === "code" && <DetailTabUnderline />}
                  <Code className="size-3.5" />
                  {msg("auto.app.optimizations.id.page.17")}
                </TabsTrigger>
              )}
              {showLogsTab && (
                <TabsTrigger value="logs" className={tabCls}>
                  {openTab === "logs" && <DetailTabUnderline />}
                  <Scroll className="size-3.5" />
                  {msg("auto.app.optimizations.id.page.18")}
                  {pingActive && <PingDot className="ms-1" />}
                </TabsTrigger>
              )}
              {showUsageTab && (
                <TabsTrigger value="usage" className={tabCls}>
                  {openTab === "usage" && <DetailTabUnderline />}
                  <Coins className="size-3.5" />
                  {msg("usage_tab.title")}
                  {pingActive && <PingDot className="ms-1" />}
                </TabsTrigger>
              )}
              {!isPhone && showContinuousTab && (
                <TabsTrigger value="continuous" className={tabCls}>
                  {openTab === "continuous" && <DetailTabUnderline />}
                  <Repeat className="size-3.5" />
                  {msg("continuous_tab.title")}
                </TabsTrigger>
              )}
              {!isPhone && showConfigTab && (
                <TabsTrigger value="config" className={tabCls}>
                  {openTab === "config" && <DetailTabUnderline />}
                  <Gear className="size-3.5" />
                  {msg("auto.app.optimizations.id.page.19")}
                </TabsTrigger>
              )}
            </DetailTabsList>

            <TabsContent ref={overviewRef} value="overview" className="space-y-6 mt-4">
              <OverviewTab
                job={job}
                isActive={isActive}
                scorePoints={scorePoints}
                payload={payload}
                payloadPending={payloadPending}
                payloadWait={payloadWait}
                source={source}
                replay={showReplay}
              />
            </TabsContent>

            {showBestVersionTab && job.blackbox_result && (
              <TabsContent value="best" className="mt-4">
                <BestVersionTab
                  result={job.blackbox_result}
                  scoreDecimals={scoreDecimals}
                  source={source}
                  jobName={job.name}
                  repository={payloadRecipe === "repo"}
                  localFolder={localRepo !== null}
                  wslFolder={wslSystem(localRepo?.path ?? "") !== null}
                  localDrafts={hasLocalDrafts(
                    (payload?.payload?.target as { repo?: unknown } | undefined)?.repo,
                  )}
                  optimizationId={job.optimization_id}
                />
              </TabsContent>
            )}

            {!isPhone && showCodeTab && (
              <TabsContent value="code" className={payloadPending ? undefined : "space-y-6 mt-4"}>
                {payloadPending ? payloadBone("code") : <CodeTab metricCode={metricCode ?? ""} />}
              </TabsContent>
            )}

            {showLogsTab && (
              <TabsContent value="logs">
                <LogsTab logs={jobLogs ?? []} liveStatus={logStreamStatus} />
              </TabsContent>
            )}

            {showUsageTab && (
              <TabsContent value="usage" className="mt-4">
                <UsageTab job={job} source={source} />
              </TabsContent>
            )}

            {!isPhone && showContinuousTab && (
              <TabsContent value="continuous">
                <ContinuousTab
                  key={`${source}:${job.optimization_id}`}
                  optimizationId={job.optimization_id}
                  source={source}
                  minimize={jobMinimizes}
                />
              </TabsContent>
            )}

            {!isPhone && (
              <TabsContent value="config" className={payloadPending ? undefined : "mt-4"}>
                {payloadPending ? (
                  payloadBone("config")
                ) : (
                  <ConfigTab job={job} payload={payload} source={source} />
                )}
              </TabsContent>
            )}
          </Tabs>
        );
      })()}
    </div>
  );
}
