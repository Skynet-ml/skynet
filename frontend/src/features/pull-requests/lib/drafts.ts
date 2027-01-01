import * as React from "react";

import type { DraftComment, SetDrafts } from "../types";

const NONE: DraftComment[] = [];
const cache = new Map<string, DraftComment[]>();
const listeners = new Set<() => void>();
// A new chat loads the page again, so memory alone would lose the comments.
const keyOf = (url: string) => `skynet.pull-review-drafts.${url}`;

function read(url: string): DraftComment[] {
  const known = cache.get(url);
  if (known) return known;
  let drafts = NONE;
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(keyOf(url)) ?? "null");
    if (Array.isArray(saved)) drafts = saved as DraftComment[];
  } catch {
    // A blocked storage or a broken text: start without comments.
  }
  cache.set(url, drafts);
  return drafts;
}

function write(url: string, drafts: DraftComment[]): void {
  cache.set(url, drafts);
  try {
    if (drafts.length) sessionStorage.setItem(keyOf(url), JSON.stringify(drafts));
    else sessionStorage.removeItem(keyOf(url));
  } catch {
    // The comments stay in memory until the page closes.
  }
  for (const listener of [...listeners]) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** The line comments that wait for the review of this pull request. Page and pane share them. */
export function useReviewDrafts(url: string) {
  const drafts = React.useSyncExternalStore(subscribe, () => read(url), () => NONE);
  const setDrafts = React.useCallback<SetDrafts>(
    (next) => write(url, typeof next === "function" ? next(read(url)) : next),
    [url],
  );
  return [drafts, setDrafts] as const;
}
