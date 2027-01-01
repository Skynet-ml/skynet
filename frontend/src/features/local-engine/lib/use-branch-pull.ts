import { useCallback, useRef } from "react";

import type { PullSummary } from "../types";
import { engineCall } from "./client";
import { useEngineRead } from "./use-engine-read";

const EVERY_MS = 60_000;

/** The pull request of the chat's branch, which no link of the chat shows. Null without an address and until its answer. */
export function useBranchPull(chatId: string, url: string | undefined): PullSummary | null {
  const merged = useRef<{ url: string | undefined; pull: PullSummary } | null>(null);
  const read = useCallback(async () => {
    // A merged pull request stays merged, so the host is not asked again.
    if (merged.current && merged.current.url === url) return merged.current;
    const answer = { url, pull: await engineCall<PullSummary>("pullReviews", "summary", url, chatId) };
    if (answer.pull.state === "merged") merged.current = answer;
    return answer;
  }, [chatId, url]);
  const { data } = useEngineRead(read, EVERY_MS, url !== undefined);
  // The last answer stays while the next one loads, and it can be of an older branch.
  return url !== undefined && data?.url === url ? data.pull : null;
}
