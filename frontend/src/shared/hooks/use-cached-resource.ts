"use client";

import * as React from "react";

// The last read of each resource, kept in memory for this page load and for one
// account: useResourceAccount empties it when the account changes. Never put
// secrets here.
const cache = new Map<string, unknown>();
const pending = new Map<string, Promise<unknown>>();
const failures = new Set<string>();
const listeners = new Map<string, Set<() => void>>();
// Counts the account changes, so a request of the former account cannot write for the next one.
let accountEpoch = 0;

function notify(key: string): void {
  listeners.get(key)?.forEach((listener) => listener());
}

/**
 * Read a resource, share the read with every caller that asks while it runs, and keep the answer.
 *
 * Args:
 *   key: The resource's cache key.
 *   fetcher: Reads the resource.
 *   fresh: Start a new read even when one runs, for a read after a change; the newest read wins.
 */
export function prefetchResource<T>(key: string, fetcher: () => Promise<T>, fresh = false): Promise<T> {
  const running = pending.get(key);
  if (running && !fresh) return running as Promise<T>;
  // With no answer to show, a new read starts clean, so an earlier prefetch's error does not flash.
  // A retry keeps the error on screen until it ends.
  if (!cache.has(key) && !fresh) failures.delete(key);
  const read: Promise<T> = fetcher().then(
    (value) => {
      if (pending.get(key) === read) {
        pending.delete(key);
        cache.set(key, value);
        failures.delete(key);
        notify(key);
      }
      return value;
    },
    (error: unknown) => {
      if (pending.get(key) === read) {
        pending.delete(key);
        // A background read that fails leaves a kept answer as it was. After a change that answer is wrong.
        if (fresh || !cache.has(key)) failures.add(key);
        notify(key);
      }
      throw error;
    },
  );
  pending.set(key, read);
  notify(key);
  return read;
}

/** Keep `value` as the answer, for a change whose result the caller knows. A read that still runs is older, so it is dropped. */
export function setResource<T>(key: string, value: T): void {
  pending.delete(key);
  failures.delete(key);
  cache.set(key, value);
  notify(key);
}

/** Forget a kept answer and a read that still runs, for a test or after a change that makes them wrong. */
export function forgetResource(key: string): void {
  pending.delete(key);
  failures.delete(key);
  cache.delete(key);
}

/**
 * Keep the cache for one account. When `account` changes in the same page (another
 * browser tab signed in), forget every answer and every read that still runs.
 *
 * Args:
 *   account: The signed-in account's identity.
 *
 * Returns:
 *   The account the cache now holds. Use it as the React key of the content that
 *   shows account data, so its own state starts new too.
 */
export function useResourceAccount(account: string): string {
  const [held, setHeld] = React.useState(account);
  // Before paint, and before the content mounts again, so no frame shows the former account.
  React.useLayoutEffect(() => {
    if (held === account) return;
    accountEpoch += 1;
    pending.clear();
    failures.clear();
    cache.clear();
    setHeld(account);
  }, [account, held]);
  return held;
}

/**
 * Tell whether another account took over the page since this component mounted,
 * so a late answer is not for the account now shown.
 */
export function useStaleAccount(): () => boolean {
  const [epoch] = React.useState(() => accountEpoch);
  return React.useCallback(() => epoch !== accountEpoch, [epoch]);
}

export interface CachedResource<T> {
  /** The last answer, shown at once; undefined until the first read ends. */
  data: T | undefined;
  /** True when the read failed and `data` is missing, or can be old because the read followed a change. */
  failed: boolean;
  /** True while a read runs. */
  loading: boolean;
  /** Read again after a change; the shown answer stays until the new one comes or `failed` is true. */
  reload: () => void;
  /** Keep the known result of a change, as setResource does. After an account change it does nothing. */
  set: (value: T) => void;
  /** True once another account took over the page, so a late answer is not for the account now shown. */
  stale: () => boolean;
}

/**
 * Show the last answer for `key` at once and read it again in the background,
 * so a tab that opened before shows its content with no blank frame.
 */
export function useCachedResource<T>(key: string, fetcher: () => Promise<T>): CachedResource<T> {
  const [data, setData] = React.useState<T | undefined>(() => cache.get(key) as T | undefined);
  const [failed, setFailed] = React.useState(false);
  const [loading, setLoading] = React.useState(false);
  const stale = useStaleAccount();
  const fetcherRef = React.useRef(fetcher);
  React.useLayoutEffect(() => {
    fetcherRef.current = fetcher;
  });

  const read = React.useCallback(
    (fresh: boolean) => {
      prefetchResource(key, () => fetcherRef.current(), fresh).catch(() => undefined);
    },
    [key],
  );
  const reload = React.useCallback(() => {
    if (!stale()) read(true);
  }, [read, stale]);
  const set = React.useCallback(
    (value: T) => {
      if (!stale()) setResource(key, value);
    },
    [key, stale],
  );

  React.useEffect(() => {
    const listener = () => {
      setData(cache.get(key) as T | undefined);
      setFailed(failures.has(key));
      setLoading(pending.has(key));
    };
    let own = listeners.get(key);
    if (!own) listeners.set(key, (own = new Set()));
    own.add(listener);
    // The first read joins a prefetch that already runs.
    read(false);
    listener();
    return () => {
      own.delete(listener);
    };
  }, [key, read]);

  return { data, failed, loading, reload, set, stale };
}
