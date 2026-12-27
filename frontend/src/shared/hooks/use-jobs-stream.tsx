"use client";

import * as React from "react";

import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { useStreamWithPollFallback } from "@/shared/hooks/use-stream-with-poll-fallback";
import { useTabActive } from "@/shared/hooks/use-tab-active";

const POLL_FALLBACK_MS = 15_000;
// The stream carries only the caller's own runs, so shared runs and fields
// such as `pausable` still need a refetch when it shows no change. Ticks come
// about 3s apart: the first tick after 7s keeps that refetch inside 10s.
const QUIET_REFRESH_MS = 7000;

/**
 * The part of a stream tick that the job lists show, or null when the tick
 * cannot be read. `log_count`, `progress_count` and `latest_metrics` move on
 * most ticks and no list shows them, so they stay out.
 */
function listedState(event: MessageEvent): string | null {
  try {
    const { active_jobs } = JSON.parse(event.data) as {
      active_jobs: Array<{ optimization_id: string; status: string; name: string | null }>;
    };
    return JSON.stringify(active_jobs.map((j) => [j.optimization_id, j.status, j.name]));
  } catch {
    return null;
  }
}

interface JobsStreamContextValue {
  /**
   * Register a callback fired when the stream shows a change, at most 10s
   * after the last one, and on each poll-fallback cycle. Returns an
   * unsubscribe function.
   */
  subscribe: (onTick: () => void) => () => void;
  /**
   * Report whether this consumer currently sees active jobs. The shared stream
   * stays open while ANY consumer reports ``true``.
   */
  reportActive: (key: string, active: boolean) => void;
}

const Ctx = React.createContext<JobsStreamContextValue | null>(null);

/**
 * Owns the single ``/optimizations/stream`` SSE connection shared by every
 * jobs-list surface (dashboard + sidebar).
 *
 * Without this, each surface opened its own stream — two connections plus
 * double the backend job-store polling whenever both were mounted. The stream
 * stays open while any consumer reports active jobs and broadcasts to all of
 * them when a run changes, with a slow refresh in between; each consumer
 * refetches its own (differently-scoped) list in response. The server emits an
 * ``idle`` event and closes the moment nothing is active, so the connection only
 * exists while there is something to watch.
 */
export function JobsStreamProvider({ children }: { children: React.ReactNode }) {
  const subscribersRef = React.useRef<Set<() => void>>(new Set());
  const activeReportsRef = React.useRef<Map<string, boolean>>(new Map());
  const [hasActive, setHasActive] = React.useState(false);
  // A closed stream needs no catch-up of its own: when the tab shows again, the
  // first event of the new stream refetches the lists.
  const tabActive = useTabActive();

  const reportActive = React.useCallback((key: string, active: boolean) => {
    if (activeReportsRef.current.get(key) === active) return;
    activeReportsRef.current.set(key, active);
    let any = false;
    for (const v of activeReportsRef.current.values()) {
      if (v) {
        any = true;
        break;
      }
    }
    setHasActive((prev) => (prev === any ? prev : any));
  }, []);

  const subscribe = React.useCallback((onTick: () => void) => {
    subscribersRef.current.add(onTick);
    return () => {
      subscribersRef.current.delete(onTick);
    };
  }, []);

  const lastTickRef = React.useRef({ listed: null as string | null, changed: false, sentAt: 0 });
  const broadcast = React.useCallback(() => {
    lastTickRef.current.sentAt = Date.now();
    for (const fn of subscribersRef.current) fn();
  }, []);
  const onTickMessage = React.useCallback(
    (event: MessageEvent) => {
      const last = lastTickRef.current;
      const listed = listedState(event);
      const changed = listed === null || listed !== last.listed;
      // The tick after a change refetches again: the GET cache can answer the
      // first refetch with a read from just before the change.
      const due = changed || last.changed || Date.now() - last.sentAt >= QUIET_REFRESH_MS;
      last.listed = listed;
      last.changed = changed;
      if (due) broadcast();
    },
    [broadcast],
  );

  const apiUrl = getRuntimeEnv().apiUrl;
  useStreamWithPollFallback({
    url: hasActive && tabActive ? `${apiUrl}/optimizations/stream` : "",
    enabled: hasActive,
    onMessage: onTickMessage,
    events: { idle: broadcast },
    closeOnEvents: ["idle"],
    poll: broadcast,
    pollIntervalMs: POLL_FALLBACK_MS,
    pollOnlyOnClosed: false,
    // Stream auth failed even after a token refresh — fall back to the
    // consumers' self-healing refetch instead of silently going stale.
    onAuthError: broadcast,
  });

  const value = React.useMemo<JobsStreamContextValue>(
    () => ({ subscribe, reportActive }),
    [subscribe, reportActive],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/**
 * Subscribe a jobs-list surface to the shared dashboard stream.
 *
 * While ``active`` is true the shared stream stays open (3s server cadence) and
 * ``onTick`` fires when an own run changes, and within 10s when none does —
 * typically a refetch of the caller's own list. Reporting ``active`` is also
 * what re-opens the stream after it went idle, so callers should pass a value
 * derived from their freshest data. A no-op when rendered outside a
 * :func:`JobsStreamProvider`.
 *
 * Args:
 *   active: Whether the caller currently has at least one active job in view.
 *   onTick: Fired on each shared stream broadcast / poll-fallback cycle.
 */
export function useJobsStream({ active, onTick }: { active: boolean; onTick: () => void }): void {
  const ctx = React.useContext(Ctx);
  const key = React.useId();
  const onTickRef = React.useRef(onTick);
  React.useEffect(() => {
    onTickRef.current = onTick;
  });

  React.useEffect(() => {
    ctx?.reportActive(key, active);
  }, [ctx, key, active]);

  React.useEffect(() => {
    if (!ctx) return;
    const unsubscribe = ctx.subscribe(() => onTickRef.current());
    return () => {
      unsubscribe();
      // Drop our active report on unmount so a surface leaving the tree can't
      // hold the shared stream open by itself.
      ctx.reportActive(key, false);
    };
  }, [ctx, key]);
}
