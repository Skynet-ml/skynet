import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "react-toastify";
import { listJobs, getOptimizationCounts, type OptimizationCounts } from "@/shared/lib/api";
import { loadRuns, useHostedRetry } from "@/features/sidebar";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useSourceSwap } from "@/shared/hooks/use-source-swap";
import type { PaginatedJobsResponse } from "@/shared/types/api";
import { NO_EDITS_IN_ROWS, runEditId, runEdits } from "@/shared/lib/list-edits";
import { msg } from "@/shared/lib/messages";
import { FETCH_PAGE_SIZE } from "../constants";

type UseJobsListArgs = {
  sessionUser: string;
  isAdmin: boolean;
};

export type UseJobsListReturn = {
  data: PaginatedJobsResponse | null;
  setData: React.Dispatch<React.SetStateAction<PaginatedJobsResponse | null>>;
  loading: boolean;
  initialLoad: boolean;
  /** A Local/Web switch is in progress: the rows on hand belong to the other side. */
  swapping: boolean;
  /** Another page is on its way: the rows on hand are the page before. */
  pageLoading: boolean;
  error: string | null;
  /** The last hosted retry failed, so the list on view can miss hosted runs. */
  hostedGaveUp: boolean;
  pageOffset: number;
  setPageOffset: React.Dispatch<React.SetStateAction<number>>;
  counts: OptimizationCounts | null;
  fetchJobs: () => Promise<void>;
};

export function useJobsList({ sessionUser, isAdmin }: UseJobsListArgs): UseJobsListReturn {
  const [loaded, setData] = useState<PaginatedJobsResponse | null>(null);
  // The renames and pins that the loaded rows already hold.
  const [editsInRows, setEditsInRows] = useState(NO_EDITS_IN_ROWS);
  const edits = runEdits.useEdits();
  const data = useMemo(() => {
    if (!loaded || !Array.isArray(loaded.items)) return loaded;
    const items = runEdits.show(loaded.items, editsInRows, runEditId);
    return items === loaded.items ? loaded : { ...loaded, items };
  }, [loaded, editsInRows, edits]);
  const [loading, setLoading] = useState(true);
  const [initialLoad, setInitialLoad] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pageOffset, setPageOffset] = useState(0);
  const [counts, setCounts] = useState<OptimizationCounts | null>(null);

  const hostedRetry = useHostedRetry();
  const { web } = useResourceMode();
  // A new side starts on its first page.
  const [pagedSide, setPagedSide] = useState(web);
  if (pagedSide !== web) {
    setPagedSide(web);
    setPageOffset(0);
  }
  const [dataSide, setDataSide] = useState(web);
  const [dataOffset, setDataOffset] = useState(0);
  // The page the user wants now, and the page the rows on hand came from.
  const wanted = useRef({ web, pageOffset });
  // Declared before the fetch effect, so a request always starts from the current page.
  useEffect(() => {
    wanted.current = { web, pageOffset };
  }, [web, pageOffset]);
  const onHand = useRef<{ web: boolean; pageOffset: number } | null>(null);
  const requestId = useRef(0);
  const appliedId = useRef(0);
  const swapping = useSourceSwap(web);

  const fetchJobs = useCallback(async () => {
    const saved = runEdits.savedNow();
    const id = ++requestId.current;
    // An answer for a page or side the user left, or older than the rows, is dropped.
    const isStale = () =>
      id < appliedId.current ||
      wanted.current.web !== web ||
      wanted.current.pageOffset !== pageOffset;
    if (!onHand.current) setLoading(true);
    try {
      const username = isAdmin ? undefined : sessionUser || undefined;
      // Always request the shared-with-me union. A true backend admin ignores
      // it (they already see everything network-wide); a non-admin gets their
      // owned runs unioned with runs shared to them. Gating this on the
      // *frontend* admin flag was a latent bug: the backend's admin check is a
      // separate allowlist, so when the two disagree (e.g. prod env drift) the
      // frontend suppressed the flag while the backend scoped the caller to
      // owner-only — silently hiding every shared run.
      const includeShared = true;
      // A linked Mac lists only the side picked in the header.
      const [result, countsResult] = await Promise.all([
        loadRuns(
          (source) =>
            listJobs({
              username,
              limit: FETCH_PAGE_SIZE,
              offset: pageOffset,
              include_shared: includeShared,
              source,
            }),
          web,
          !web,
        ),
        (web
          ? getOptimizationCounts(undefined, includeShared, "hosted")
          : getOptimizationCounts(username, includeShared)
        ).catch(() => null),
      ]);
      if (isStale()) return;
      appliedId.current = id;
      const sameSide = onHand.current?.web === web;
      onHand.current = { web, pageOffset };
      hostedRetry.failed(result.hostedFailed);
      setData(result);
      setDataOffset(pageOffset);
      setEditsInRows(saved);
      // Counts of the other side are no stand-in for a failed count.
      if (countsResult || !sameSide) setCounts(countsResult);
      setError(null);
    } catch (e) {
      if (isStale()) return;
      appliedId.current = id;
      const message = e instanceof Error ? e.message : msg("dashboard.load_error");
      const last = onHand.current;
      if (last?.web === web && last.pageOffset !== pageOffset) {
        // The rows of the page before stay, so the pager goes back to that page.
        toast.error(message);
        setPageOffset(last.pageOffset);
        return;
      }
      if (last && last.web !== web) {
        onHand.current = null;
        setData(null);
        setCounts(null);
      }
      setError(message);
    }
    // Also after a failure, so a failed load never leaves the skeleton up.
    setDataSide(web);
    setLoading(false);
    setInitialLoad(false);
  }, [sessionUser, isAdmin, pageOffset, hostedRetry.failed, web]);

  useEffect(() => {
    void fetchJobs();
  }, [fetchJobs, hostedRetry.reloadKey]);

  return {
    data,
    setData,
    // An empty list with a hosted retry still to come is loading, so it does
    // not show "no runs"; a list with rows keeps its pager usable.
    loading: loading || (hostedRetry.pending && !data?.total),
    initialLoad,
    swapping: swapping || dataSide !== web,
    pageLoading: loaded !== null && dataOffset !== pageOffset,
    error,
    hostedGaveUp: hostedRetry.gaveUp,
    pageOffset,
    setPageOffset,
    counts,
    fetchJobs,
  };
}
