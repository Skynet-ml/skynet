import { useWait, type Wait } from "@/shared/hooks/use-wait";

/** The last read of each resource. It can begin before its tab opens. */
const reads = new Map<string, { began: number; ended: boolean }>();

/** `fetcher` for `prefetchResource` and `useCachedResource`, with the start of each read kept. */
export function timedRead<T>(resource: string, fetcher: () => Promise<T>): () => Promise<T> {
  return () => {
    const entry = { began: Date.now(), ended: false };
    reads.set(resource, entry);
    const read = fetcher();
    const end = () => {
      entry.ended = true;
    };
    read.then(end, end);
    return read;
  };
}

/**
 * Follow the first read of a resource, from its real start.
 *
 * `loading` is true while there is no answer to show and no error. `kind` names the wait when
 * many resources take about the same time, as the files of a skill do.
 */
export function useFirstLoadWait(
  resource: string,
  loading: boolean,
  failed: boolean,
  kind = resource,
): Wait | null {
  const read = reads.get(resource);
  const startedAt = read && !(loading && read.ended) ? read.began : null;
  return useWait({
    key: `first-load:${kind}`,
    // The start names the read, so a read that this map did not see teaches nothing.
    subject: `${resource}:${startedAt}`,
    active: loading,
    startedAt,
    failed: failed || startedAt === null,
  });
}
