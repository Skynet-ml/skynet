import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { PullReviewsApi } from "@/features/local-engine/types";
import { START_WAIT_MS, engineIsOff, engineStarts } from "../lib/engine-errors";
import { onPullChange } from "../lib/changes";
import { listed, type ListedPull } from "../lib/map";
import { text } from "../text";
import type { Load } from "../types";

type Answer = Awaited<ReturnType<PullReviewsApi["list"]>>;
const NONE: ListedPull[] = [];

/** The pull requests of all projects on this Mac. */
export function usePulls() {
  const [pulls, setPulls] = React.useState<ListedPull[] | null>(null);
  const [load, setLoad] = React.useState<Load | "off">("loading");
  const turn = React.useRef(0);
  const toldPartial = React.useRef(false);

  const read = React.useCallback(() => {
    const now = ++turn.current;
    const ask = async (): Promise<void> => {
      try {
        const answer = await engineCall<Answer>("pullReviews", "list");
        if (now !== turn.current) return;
        const none = !answer.pulls.length && answer.failures.length > 0;
        if (none) return setLoad((last) => (last === "ready" ? last : "failed"));
        setPulls(answer.pulls.map(listed));
        setLoad("ready");
        if (answer.failures.length && !toldPartial.current) toast.warn(text("some_failed"));
        toldPartial.current = answer.failures.length > 0;
      } catch (error) {
        if (now !== turn.current) return;
        if (engineStarts(error)) setTimeout(() => now === turn.current && void ask(), START_WAIT_MS);
        else if (engineIsOff(error)) setLoad("off");
        // A list on screen stays when a later read fails.
        else setLoad((last) => (last === "ready" ? last : "failed"));
      }
    };
    void ask();
  }, []);

  React.useEffect(() => {
    read();
    const stop = onPullChange(read);
    const seen = () => {
      if (document.visibilityState === "visible") read();
    };
    document.addEventListener("visibilitychange", seen);
    return () => {
      turn.current++;
      stop();
      document.removeEventListener("visibilitychange", seen);
    };
  }, [read]);

  return {
    pulls: pulls ?? NONE,
    load,
    retry: () => {
      setLoad("loading");
      read();
    },
  };
}
