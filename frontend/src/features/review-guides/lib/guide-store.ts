import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { PullAddress, ReviewGuideState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { notifyUser, requestNotificationPermission } from "@/shared/lib/os-notifications";

export interface GuideEntry {
  state: ReviewGuideState | null;
  failed: boolean;
}

const POLL_MS = 4_000;
const EMPTY: GuideEntry = { state: null, failed: false };

const entries = new Map<string, GuideEntry>();
const viewers = new Map<string, Set<() => void>>();
const timers = new Map<string, ReturnType<typeof setTimeout>>();
/** The number of the last read. The answer of an older one does not count. */
const reads = new Map<string, number>();

function set(url: string, next: GuideEntry): void {
  entries.set(url, next);
  for (const viewer of [...(viewers.get(url) ?? [])]) viewer();
}

function settled(url: string, state: ReviewGuideState): void {
  const failed = state.run?.status === "failed";
  const words = msg(failed ? "review_guides.failed" : "review_guides.ready");
  if (!viewers.get(url)?.size) (failed ? toast.error : toast.success)(words);
  notifyUser(words);
}

/** The engine writes on after the tab closes, so the reads go on until the guide is there. */
async function read(url: string, pull: PullAddress): Promise<void> {
  clearTimeout(timers.get(url));
  timers.delete(url);
  const mine = (reads.get(url) ?? 0) + 1;
  reads.set(url, mine);
  try {
    const { project, host, repository, number } = pull;
    const state = await engineCall<ReviewGuideState>("reviewGuides", "get", {
      project,
      host,
      repository,
      number,
    });
    if (reads.get(url) !== mine) return;
    const last = entries.get(url)?.state;
    set(url, { state, failed: false });
    if (last?.run?.status === "running" && state.run?.status !== "running") settled(url, state);
  } catch {
    if (reads.get(url) !== mine) return;
    const last = entries.get(url)?.state ?? null;
    set(url, { state: last, failed: !last });
  }
  if (entries.get(url)?.state?.run?.status !== "running") return;
  clearTimeout(timers.get(url));
  timers.set(
    url,
    setTimeout(() => void read(url, pull), POLL_MS),
  );
}

/** The guide of one pull request. */
export function useGuide(url: string, pull: PullAddress, head: string | null) {
  const { project, host, repository, number } = pull;
  const subscribe = React.useCallback(
    (viewer: () => void) => {
      const own = viewers.get(url) ?? new Set();
      viewers.set(url, own.add(viewer));
      return () => void own.delete(viewer);
    },
    [url],
  );
  const entry = React.useSyncExternalStore(
    subscribe,
    () => entries.get(url) ?? EMPTY,
    () => EMPTY,
  );
  const reload = React.useCallback(
    () => read(url, { project, host, repository, number }),
    [url, project, host, repository, number],
  );
  // A new commit makes the guide old, so it is read again.
  React.useEffect(() => void reload(), [reload, head]);

  const write = async () => {
    requestNotificationPermission();
    try {
      await engineCall("reviewGuides", "write", { project, host, repository, number });
    } catch {
      toast.error(msg("review_guides.write_failed"));
    }
    await reload();
  };
  return { ...entry, reload, write };
}
